#!/usr/bin/env python3
"""Small client for the Tripo 3D API (v3, https://openapi.tripo3d.ai/v3).

Standard library only (Python 3.9+). The key comes from TRIPO_API_KEY in the
environment, else from the .env file in the folder you run this from (read through
costs.py beside this file, never sourced). It is never printed, logged or written,
also not in dry-run output or error messages.

Paid commands (each needs --max-credits; --dry-run prints the request and price
and sends nothing that costs credits):
  image-to-model   one picture -> textured or bare mesh (P series)
  rig-check        is a model riggable (free, but still capped and logged)
  rig              auto rig a model by task id
  retarget         preset animation(s) on a rigged model by task id
Free commands:
  balance          API balance in credits
  status           one task's state, cost and expiry
  download         fetch an existing task's files, task.json, and log it if a ledger is set

Rules kept here:
- The balance and the price are printed first. The call is refused when the price is
  unknown, above --max-credits, above the balance, or when the balance cannot be read.
- A paid request is sent at most once: no retry after an error or a timeout.
  Polling a task's status may retry.
- On success the model and its preview are downloaded at once (Tripo deletes files
  after 7 days), checked, and described in <task_id>.task.json beside them. When
  COSTS_LEDGER names a file, one ledger entry records the credits Tripo reports.
"""
import argparse
import datetime
import json
import math
import os
import random
import re
import shlex
import struct
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import costs  # noqa: E402  (key lookup, optional cost ledger)

API_BASE = "https://openapi.tripo3d.ai/v3"
USER_AGENT = "game-asset-tripo/1"

# ---------------------------------------------------------------- prices
# Credits per call; 1 credit = $0.01 (https://developers.tripo3d.ai/en/docs/billing).
# Source of every number: https://developers.tripo3d.ai/en/pricing, read 2026-12-24.
# Prices change: compare with that page before relying on them.
# A combination not in this table is refused (no price known, no call).
PRICE_SOURCE = "https://developers.tripo3d.ai/en/pricing (read 2026-12-24)"
PRICES = {
    "image-to-model P1-20260311 no-texture": 40,         # Image to 3D, P1, No Texture $0.40
    "image-to-model P1-20260311 standard-texture": 50,   # Image to 3D, P1, Standard Texture $0.50
    "image-to-model P2-20260801 no-texture": 100,        # Image to 3D, P2, No Texture $1.00
    "image-to-model P2-20260801 standard-texture": 110,  # Image to 3D, P2, Standard Texture $1.10
    "rig-check": 0,                                      # Rig Check, Free
    "rig v3.0-20260909": 25,                                           # Auto Rig $0.25
    "retarget per animation": 10,                        # Animation Retarget $0.10 / animation
}
# texture_quality values priced as "Standard Texture". `fast` costs the same as
# standard per docs/generation-image-to-model/p. `detailed` and
# `extreme` map to add-ons whose exact match is not stated: refused.
STANDARD_PRICED_QUALITIES = ("standard", "fast")
FACE_LIMITS = {"P1-20260311": (50, 20000), "P2-20260801": (48, 50000)}  # P-series doc
RIG_MODELS = tuple(k.split(" ", 1)[1] for k in PRICES if k.startswith("rig "))
RIG_TYPES = ("biped", "quadruped", "hexapod", "octopod", "avian", "serpentine", "aquatic", "others")
RIG_SPECS = ("tripo", "mixamo", "actorcore", "unity", "unreal", "vrm")
MAX_IMAGE_BYTES = 20 * 1024 * 1024
UNKNOWN_HELP = ("The task may exist and may be billed; it was NOT resent. Check the usage page in the "
                "Tripo console before trying again.")
TERMINAL_FAIL = ("failed", "cancelled", "banned", "expired")
TASK_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,80}$")


class TripoError(Exception):
    pass


class Refused(TripoError):
    pass


class OutcomeUnknown(TripoError):
    """A paid request was sent and no answer came back. Never resent."""


class TaskFailed(TripoError):
    def __init__(self, msg, data):
        TripoError.__init__(self, msg)
        self.data = data


class NetError(Exception):
    pass


# ---------------------------------------------------------------- output (key-safe)

_SECRETS = []


def redact(text):
    text = str(text)
    for s in _SECRETS:
        if s:
            text = text.replace(s, "[redacted]")
    return text


def say(msg="", err=False):
    print(redact(msg), file=sys.stderr if err else sys.stdout)


def now_iso():
    return datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


# ---------------------------------------------------------------- HTTP layer

class Response(object):
    def __init__(self, status, data, headers=None):
        self.status = status
        self.data = data
        self.headers = headers or {}

    def json(self):
        try:
            return json.loads(self.data.decode("utf-8"))
        except (ValueError, UnicodeDecodeError, AttributeError):
            return None


class Http(object):
    """The only place that touches the network. Tests replace it with a fake."""

    def request(self, method, url, headers=None, body=None, timeout=60, redirects=False):
        req = urllib.request.Request(url, data=body, headers=headers or {}, method=method)
        opener = urllib.request.build_opener(costs.HttpsRedirect if redirects else costs.NoRedirect)
        try:
            resp = opener.open(req, timeout=timeout)
            return Response(resp.status, resp.read(), dict(resp.headers))
        except urllib.error.HTTPError as err:
            try:
                data = err.read()
            except costs.LOST_ANSWER:
                data = b""
            return Response(err.code, data, dict(err.headers or {}))
        except costs.LOST_ANSWER as err:
            raise NetError(err.__class__.__name__)


# ---------------------------------------------------------------- pricing

def price_image_to_model(model, texture, pbr, quality):
    if model not in FACE_LIMITS:
        raise Refused("no known price for model %r (priced: %s)" % (model, ", ".join(sorted(FACE_LIMITS))))
    textured = bool(texture or pbr)
    if textured and quality not in STANDARD_PRICED_QUALITIES:
        raise Refused("no known price for texture_quality %r (priced: %s)"
                      % (quality, ", ".join(STANDARD_PRICED_QUALITIES)))
    return PRICES["image-to-model %s %s" % (model, "standard-texture" if textured else "no-texture")]


def usd(credits):
    return "$%.2f" % (credits / 100.0)


# ---------------------------------------------------------------- client

class Client(object):
    def __init__(self, key, http=None, base=API_BASE, sleep=time.sleep):
        self.key = key
        if key:
            _SECRETS.append(key)
        self.http = http or Http()
        self.base = base.rstrip("/")
        self.sleep = sleep

    def _headers(self, content_type=None):
        if not self.key:
            raise Refused("no TRIPO_API_KEY in the environment or .env")
        h = {"Authorization": "Bearer " + self.key, "Accept": "application/json", "User-Agent": USER_AGENT}
        if content_type:
            h["Content-Type"] = content_type
        return h

    # -- free reads

    def balance(self):
        """(credits or None, note)."""
        if not self.key:
            amount, note = None, "no TRIPO_API_KEY is set, so the balance cannot be read"
        else:
            try:
                r = self.http.request("GET", self.base + "/account/balance", self._headers(), timeout=20)
                d = r.json()
                data = d.get("data") if isinstance(d, dict) else None
                amount = None
                if r.status == 200 and isinstance(data, dict):
                    amount = costs._num(data.get("balance"))
                note = None if amount is not None else "Tripo answered HTTP %d" % r.status
            except NetError:
                amount, note = None, "could not reach Tripo (network error)"
        return amount, note

    def task(self, task_id):
        """GET /tasks/{id} once. Returns the data dict; raises NetError or TripoError."""
        r = self.http.request("GET", self.base + "/tasks/" + task_id, self._headers(), timeout=30)
        d = r.json()
        if r.status == 200 and isinstance(d, dict) and isinstance(d.get("data"), dict):
            return d["data"]
        raise TripoError("task query: " + api_error(r))

    def wait(self, task_id, resume, timeout=900, interval=3, max_net_failures=10):
        """Poll until success (returns data) or a terminal failure (raises TaskFailed).
        `resume` is the command that fetches the task later.
        Network errors and 429/5xx while polling are retried; this sends nothing paid."""
        start = time.time()
        failures, last = 0, None
        while True:
            try:
                data = self.task(task_id)
                failures = 0
            except (NetError, TripoError) as err:
                failures += 1
                if failures >= max_net_failures:
                    raise OutcomeUnknown("polling stopped after %d failed queries (%s); task %s may still "
                                         "finish and may be billed. Nothing was resent. Run `tripo.py status "
                                         "%s` later, then `%s`" % (failures, redact(err), task_id, task_id, resume))
                data = None
            if data is not None:
                st = str(data.get("status"))
                line = "%s %s%%" % (st, data.get("progress", "?"))
                if line != last:
                    say("  task %s: %s" % (task_id, line))
                    last = line
                if st == "success":
                    return data
                if st in TERMINAL_FAIL:
                    raise TaskFailed("task %s ended %s: %s" % (task_id, st, task_error(data)), data)
            if time.time() - start > timeout:
                raise OutcomeUnknown("task %s still not finished after %ds; it may be billed. Nothing was "
                                     "resent. Run `tripo.py status %s` later, then `%s`"
                                     % (task_id, timeout, task_id, resume))
            self.sleep(interval)

    # -- requests that may cost credits

    def upload(self, path):
        """POST /files once (multipart). Not on the pricing page: free."""
        with open(path, "rb") as fh:
            blob = fh.read()
        boundary = "----tripo" + uuid.uuid4().hex
        ctype = "image/png" if blob[:8] == b"\x89PNG\r\n\x1a\n" else "image/jpeg"
        name = os.path.basename(path).replace('"', "")
        body = b"".join([
            ("--%s\r\n" % boundary).encode(),
            ('Content-Disposition: form-data; name="file"; filename="%s"\r\n' % name).encode(),
            ("Content-Type: %s\r\n\r\n" % ctype).encode(), blob, b"\r\n",
            ("--%s--\r\n" % boundary).encode()])
        try:
            r = self.http.request("POST", self.base + "/files",
                                  self._headers("multipart/form-data; boundary=" + boundary), body, timeout=120)
        except NetError as err:
            raise TripoError("image upload got no answer (%s); no generation was requested" % err)
        d = r.json()
        tok = ((d or {}).get("data") or {}).get("file_token") if isinstance(d, dict) else None
        if r.status != 200 or not isinstance(tok, str) or not tok:
            raise TripoError("image upload failed: " + api_error(r))
        return tok

    def create(self, path, body):
        """Send one paid request exactly once. Returns the new task id."""
        try:
            r = self.http.request("POST", self.base + path, self._headers("application/json"),
                                  json.dumps(body).encode("utf-8"), timeout=60)
        except NetError as err:
            raise OutcomeUnknown("no complete answer from Tripo to POST %s (%s). %s" % (path, err, UNKNOWN_HELP))
        d = r.json()
        if r.status >= 500 or (r.status == 200 and not isinstance(d, dict)):
            raise OutcomeUnknown("no usable answer from Tripo to POST %s (%s). %s"
                                 % (path, api_error(r), UNKNOWN_HELP))
        tid = ((d or {}).get("data") or {}).get("task_id") if isinstance(d, dict) else None
        if r.status != 200 or (isinstance(d, dict) and d.get("code") not in (0, None)) or not tid:
            raise TripoError("Tripo refused POST %s: %s (not resent)" % (path, api_error(r)))
        if not TASK_ID_RE.match(str(tid)):
            raise TripoError("Tripo returned an unexpected task id")
        return str(tid)

    def fetch(self, url, tries=3):
        """Download a result file (no key sent to the file host). Free, so retried."""
        p = urllib.parse.urlparse(url or "")
        if p.scheme != "https" or not p.hostname:
            raise TripoError("refusing a non-https download url")
        last = None
        for i in range(tries):
            try:
                r = self.http.request("GET", url, {"User-Agent": USER_AGENT}, timeout=300, redirects=True)
                if r.status == 200:
                    return r.data
                last = "HTTP %d" % r.status
            except NetError as err:
                last = str(err)
            if i + 1 < tries:
                self.sleep(2 * (i + 1))
        raise TripoError("download failed (%s)" % last)


def api_error(r):
    d = r.json()
    if isinstance(d, dict):
        parts = ["HTTP %d" % r.status]
        if d.get("code") is not None:
            parts.append("code %s" % d.get("code"))
        if d.get("message"):
            parts.append(str(d.get("message")))
        if d.get("suggestion"):
            parts.append("(suggestion: %s)" % d.get("suggestion"))
        return redact(" ".join(parts))
    return "HTTP %d" % r.status


def task_error(data):
    bits = []
    if data.get("error_code") is not None:
        bits.append("error_code %s" % data.get("error_code"))
    if data.get("error_message"):
        bits.append(str(data.get("error_message")))
    return redact(" ".join(bits) or "Tripo gave no message")


# ---------------------------------------------------------------- files

def check_image(path):
    """Local picture: exists, PNG or JPEG (the upload endpoint takes those), <= 20 MB, >= 256 px."""
    if not os.path.isfile(path):
        raise Refused("picture not found: %s" % path)
    size = os.path.getsize(path)
    if size == 0 or size > MAX_IMAGE_BYTES:
        raise Refused("picture must be 1 byte to 20 MB, is %d bytes" % size)
    with open(path, "rb") as fh:
        head = fh.read(32)
    if head[:8] == b"\x89PNG\r\n\x1a\n":
        w, h = struct.unpack(">II", head[16:24])
        if w < 256 or h < 256:
            raise Refused("picture is %dx%d; Tripo wants at least 256x256" % (w, h))
        return {"format": "png", "bytes": size, "width": w, "height": h}
    if head[:3] == b"\xff\xd8\xff":
        return {"format": "jpeg", "bytes": size}
    raise Refused("picture must be PNG or JPEG")


def model_ext(url, blob):
    ext = os.path.splitext(urllib.parse.urlparse(url).path)[1].lower().lstrip(".")
    if blob[:4] == b"glTF":
        return "glb"
    if blob[:18] == b"Kaydara FBX Binary":
        return "fbx"
    return ext if re.match(r"^[a-z0-9]{2,5}$", ext or "") else "bin"


def check_model(blob, ext):
    if not blob:
        raise TripoError("downloaded model is empty")
    if ext == "glb" and blob[:4] != b"glTF":
        raise TripoError("downloaded .glb does not start with the glTF magic bytes")
    if ext == "fbx" and not (blob[:18] == b"Kaydara FBX Binary" or b"FBX" in blob[:200]):
        raise TripoError("downloaded .fbx is not an FBX file")


def image_ext(blob):
    if blob[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if blob[:3] == b"\xff\xd8\xff":
        return "jpg"
    if blob[:4] == b"RIFF" and blob[8:12] == b"WEBP":
        return "webp"
    return None


def write_bytes(path, blob):
    with open(path, "wb") as fh:
        fh.write(blob)


def write_json(path, data):
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(redact(json.dumps(data, indent=1)) + "\n")


def record_path(out, task_id):
    return os.path.join(out, "%s.task.json" % task_id)


def model_url_of(output):
    for k in ("model_url", "pbr_model_url", "base_model_url"):
        if isinstance(output.get(k), str) and output.get(k):
            return output[k]
    return None


def download_outputs(client, data, out, task_id):
    """Download model + preview at once. Returns dict of file names (relative to out)."""
    if data.get("files_expired") is True:
        raise TripoError("task %s files have expired at Tripo (files_expired)" % task_id)
    output = data.get("output") or {}
    files = {}
    url = model_url_of(output)
    if url:
        blob = client.fetch(url)
        ext = model_ext(url, blob)
        check_model(blob, ext)
        name = "%s.%s" % (task_id, ext)
        write_bytes(os.path.join(out, name), blob)
        files["model"] = name
        files["model_bytes"] = len(blob)
    prev = output.get("rendered_image_url")
    if isinstance(prev, str) and prev:
        blob = client.fetch(prev)
        ext = image_ext(blob)
        if not blob or not ext:
            raise TripoError("downloaded preview is empty or not an image")
        name = "%s_preview.%s" % (task_id, ext)
        write_bytes(os.path.join(out, name), blob)
        files["preview"] = name
    return files


# ---------------------------------------------------------------- one paid run

def preflight(client, price, max_credits):
    """Print balance and price; return (ok, balance, reason)."""
    bal, note = client.balance()
    say("PREFLIGHT %s" % costs.LABELS["tripo"])
    say("  balance: %s%s" % ("unknown" if bal is None else "%g credits (%s)" % (bal, usd(bal)),
                             " (%s)" % note if note else ""))
    say("  price: %s" % ("unknown" if price is None else "%g credits (%s), %s" % (price, usd(price), PRICE_SOURCE)))
    say("  max credits: %g" % max_credits)
    reason = None
    if price is None:
        reason = "no known price"
    elif price > max_credits:
        reason = "price %g is above --max-credits %g" % (price, max_credits)
    elif bal is None:
        reason = "balance cannot be read"
    elif price > bal:
        reason = "price %g is above the balance %g" % (price, bal)
    if reason:
        say("  REFUSED: %s; nothing was sent" % reason)
        return False, bal, reason
    say("  left after: %g credits" % (bal - price))
    say("  OK to send")
    return True, bal, None


def ledger_note(task_id, endpoint, extra):
    return "task %s; %s%s" % (task_id, endpoint, "; " + extra if extra else "")


def already_logged(task_id):
    """True when the final result is in the ledger (a lost task has a failed row without a cost)."""
    marker = "task %s;" % task_id
    return any(e.get("provider") == "tripo" and marker in (e.get("note") or "")
               and (e.get("status") == "ok" or e.get("cost") is not None) for e in costs.read_ledger())


def download_command(task_id, out, slug):
    return "tripo.py download %s --out %s --slug %s" % (task_id, shlex.quote(out), shlex.quote(slug))


def finish(client, data, rec, out, kind, slug, extra_note):
    """Write files, task.json and the ledger entry for a successful task."""
    task_id = rec["task_id"]
    credits = data.get("credits_consumed")
    try:
        credits = None if credits is None else float(credits)
    except (TypeError, ValueError):
        credits = None
    rec.update({"status": data.get("status"), "type": data.get("type"), "credits_consumed": credits,
                "cost_amount": data.get("cost_amount"), "currency": data.get("currency"),
                "files_expire_at": data.get("files_expire_at"), "created_at": data.get("created_at"),
                "completed_at": data.get("completed_at")})
    if data.get("type") == "animate_prerigcheck" or "riggable" in (data.get("output") or {}):
        rec["result"] = {k: (data.get("output") or {}).get(k) for k in ("riggable", "rig_type")}
    files, problem = {}, None
    try:
        files = download_outputs(client, data, out, task_id)
        rec.update({"files": files, "downloaded_at": now_iso()})
    except (TripoError, OSError) as err:
        problem = err  # the task was charged: still write task.json and the ledger entry
        rec.update({"files": {}, "download_error": redact(err)})
    write_json(record_path(out, task_id), rec)
    if credits is None:
        say("WARNING: Tripo did not report credits_consumed; ledger cost left empty", err=True)
    if not already_logged(task_id):
        model_file = os.path.join(out, files["model"]) if files.get("model") else record_path(out, task_id)
        costs.record(kind, "%s: %s" % (slug, rec["endpoint"]), "tripo", model=rec.get("model_version"),
                     cost=credits, unit="credits", status="ok", file=model_file,
                     note=ledger_note(task_id, rec["endpoint"], extra_note))
    if problem is not None:
        raise TripoError("%s; task %s succeeded and was charged; fetch it again (free) with `%s` before %s"
                         % (problem, task_id, download_command(task_id, out, slug), data.get("files_expire_at")))
    say("DONE task %s: %s credits; files in %s: %s; expires %s"
        % (task_id, "unknown" if credits is None else "%g" % credits, out,
           ", ".join(v for k, v in files.items() if k in ("model", "preview")) or "none",
           data.get("files_expire_at")))
    return 0


def run_paid(client, args, endpoint, body, price, kind, rec_extra, extra_note, upload_path=None):
    """Shared flow: preflight -> (dry run | upload -> send once -> poll -> download -> log)."""
    out = os.path.abspath(args.out)
    if args.dry_run:
        bal, note = client.balance()  # free read
        reason = None
        if price is None:
            reason = "no known price"
        elif price > args.max_credits:
            reason = "price above --max-credits"
        elif bal is None:
            reason = "balance cannot be read"
        elif price > bal:
            reason = "price above the balance"
        doc = {"dry_run": True, "command": args.cmd, "slug": args.slug, "out": out,
               "steps": [], "price_credits": price, "price_usd": usd(price) if price is not None else None,
               "price_source": PRICE_SOURCE, "max_credits": args.max_credits,
               "balance_credits": bal, "balance_note": note,
               "decision": "would send" if reason is None else "would refuse: " + reason}
        if upload_path:
            doc["steps"].append({"method": "POST", "url": client.base + "/files",
                                 "multipart_field": "file", "file": upload_path,
                                 "image": check_image(upload_path),
                                 "price_credits": 0, "note": "upload is not on the pricing page (free); "
                                 "its file_token replaces <file_token> below"})
        doc["steps"].append({"method": "POST", "url": client.base + endpoint, "body": body,
                             "price_credits": price})
        doc["steps"].append({"method": "GET", "url": client.base + "/tasks/<task_id>",
                             "note": "poll every %gs, up to %ds" % (args.poll_interval, args.timeout)})
        doc["replay_args"] = rec_extra.get("replay_args")
        say(json.dumps(doc, indent=1))
        return 0
    ok, _, _ = preflight(client, price, args.max_credits)
    if not ok:
        return 1
    costs.prepare_output(os.path.join(out, "task.json"))
    if upload_path:
        token = client.upload(upload_path)
        body = dict(body, input=token)
        say("  uploaded %s" % os.path.basename(upload_path))

    def log_unknown(err, task_id):
        costs.record(kind, "%s: %s" % (args.slug, endpoint), "tripo", model=body.get("model"), unit="credits",
                     status="failed", note=ledger_note(task_id, endpoint, "outcome unknown: " + redact(err)[:200]))

    try:
        task_id = client.create(endpoint, body)
    except OutcomeUnknown as err:
        log_unknown(err, "unknown")
        raise
    say("SENT POST %s -> task %s (sent once; never resent)" % (endpoint, task_id))
    rec = {"task_id": task_id, "endpoint": endpoint, "slug": args.slug, "tool": "tripo.py",
           "model_version": body.get("model"), "options": body, "price_expected": price,
           "price_source": PRICE_SOURCE, "sent_at": now_iso(), "status": "sent"}
    rec.update({k: v for k, v in rec_extra.items() if k != "replay_args"})
    write_json(record_path(out, task_id), rec)  # kept even if polling stops
    try:
        data = client.wait(task_id, download_command(task_id, out, args.slug), args.timeout, args.poll_interval)
    except OutcomeUnknown as err:
        log_unknown(err, task_id)
        raise
    except TaskFailed as err:
        d = err.data
        credits = d.get("credits_consumed")
        rec.update({"status": d.get("status"), "error_code": d.get("error_code"),
                    "error_message": d.get("error_message"), "credits_consumed": credits})
        write_json(record_path(out, task_id), rec)
        costs.record(kind, "%s: %s" % (args.slug, endpoint), "tripo", model=rec.get("model_version"),
                     cost=float(credits) if credits is not None else 0.0, unit="credits", status="failed",
                     file=record_path(out, task_id),
                     note=ledger_note(task_id, endpoint, "%s: %s%s" % (
                         d.get("status"), task_error(d),
                         "" if credits is not None else "; cost 0 because Tripo does not charge failed "
                         "or cancelled tasks (docs/billing)")))
        say("FAILED: %s" % err, err=True)
        return 1
    return finish(client, data, rec, out, kind, args.slug, extra_note)


# ---------------------------------------------------------------- commands

def cmd_balance(client, _args):
    bal, note = client.balance()
    say("%s: %s%s" % (costs.LABELS["tripo"], "unknown" if bal is None else "%g credits (%s)" % (bal, usd(bal)),
                      "  " + note if note else ""))
    return 0 if bal is not None else 1


def cmd_image_to_model(client, a):
    texture = a.texture or a.pbr
    if a.pbr and not a.texture:
        raise Refused("--pbr with --no-texture contradicts itself (Tripo forces texture on with pbr)")
    try:
        price = price_image_to_model(a.model, a.texture, a.pbr, a.texture_quality)
    except Refused as err:
        say("REFUSED: %s; nothing was sent" % err)
        return 1
    lo, hi = FACE_LIMITS[a.model]
    if not lo <= a.face_limit <= hi:
        raise Refused("face_limit %d is outside %d-%d for %s" % (a.face_limit, lo, hi, a.model))
    image = os.path.abspath(a.image)
    check_image(image)
    rng = random.SystemRandom()
    model_seed = a.model_seed if a.model_seed is not None else rng.randint(1, 2 ** 31 - 1)
    texture_seed = None
    if texture:
        texture_seed = a.texture_seed if a.texture_seed is not None else rng.randint(1, 2 ** 31 - 1)
    body = {"input": "<file_token>", "model": a.model, "face_limit": a.face_limit,
            "texture": bool(texture), "pbr": bool(a.pbr), "model_seed": model_seed}
    if texture:
        body["texture_quality"] = a.texture_quality
        body["texture_seed"] = texture_seed
    replay = "--model-seed %d" % model_seed + ("" if texture_seed is None else " --texture-seed %d" % texture_seed)
    rec_extra = {"image": costs.rel_file(image),
                 "seeds": {"model_seed": model_seed, "texture_seed": texture_seed}, "replay_args": replay}
    note = "face_limit %d, texture %s, pbr %s, seeds %s/%s" % (a.face_limit, texture, a.pbr, model_seed, texture_seed)
    return run_paid(client, a, "/generation/image-to-model", body, price, "mesh", rec_extra, note,
                    upload_path=image)


def need_task_id(tid):
    if not TASK_ID_RE.match(tid or ""):
        raise Refused("task id must be letters, digits, '-' or '_'")
    return tid


def cmd_rig_check(client, a):
    body = {"input": need_task_id(a.task_id)}
    return run_paid(client, a, "/animations/rig-check", body, PRICES["rig-check"], "other",
                    {"source_task_id": a.task_id}, "source %s" % a.task_id)


def cmd_rig(client, a):
    body = {"input": need_task_id(a.task_id), "model": a.rig_model, "rig_type": a.rig_type,
            "out_format": a.out_format}
    if a.rig_type == "biped":
        body["spec"] = a.spec
    return run_paid(client, a, "/animations/rig", body, PRICES["rig " + a.rig_model], "mesh",
                    {"source_task_id": a.task_id}, "source %s, %s %s" % (a.task_id, a.rig_type, a.spec))


def cmd_retarget(client, a):
    anims = a.animation
    if not 1 <= len(anims) <= 5:
        raise Refused("give 1 to 5 --animation presets")
    for p in anims:
        if not re.match(r"^preset:[a-z0-9_:-]+$", p):
            raise Refused("animation must look like preset:walk")
    body = {"input": need_task_id(a.task_id), "out_format": a.out_format, "animate_in_place": bool(a.in_place)}
    if len(anims) == 1:
        body["animation"] = anims[0]
    else:
        body["animations"] = anims
    price = PRICES["retarget per animation"] * len(anims)
    return run_paid(client, a, "/animations/retarget", body, price, "mesh",
                    {"source_task_id": a.task_id, "animations": anims},
                    "source %s, %s, in place %s" % (a.task_id, ",".join(anims), bool(a.in_place)))


def cmd_status(client, a):
    data = client.task(need_task_id(a.task_id))
    keep = ("task_id", "type", "status", "progress", "error_code", "error_message", "credits_consumed",
            "cost_amount", "files_expired", "files_expire_at", "created_at", "completed_at", "output")
    say(json.dumps({k: data.get(k) for k in keep if k in data}, indent=1))
    return 0


def cmd_download(client, a):
    tid = need_task_id(a.task_id)
    data = client.task(tid)
    if data.get("status") != "success":
        say("task %s is %s: %s" % (tid, data.get("status"), task_error(data)))
        return 1
    out = os.path.abspath(a.out)
    os.makedirs(out, exist_ok=True)
    rec = {}
    try:
        with open(record_path(out, tid), "r", encoding="utf-8") as fh:
            rec = json.load(fh)
    except (OSError, ValueError):
        rec = {"task_id": tid, "endpoint": "(unknown: downloaded later)", "slug": a.slug,
               "tool": "tripo.py"}
    rec["task_id"] = tid
    kind = "other" if data.get("type") == "animate_prerigcheck" else "mesh"
    return finish(client, data, rec, out, kind, a.slug, "downloaded with `tripo.py download`")


# ---------------------------------------------------------------- CLI

def credit_cap(text):
    value = costs._num(text)
    if value is None or value < 0:
        raise argparse.ArgumentTypeError("must be a finite number of at least 0")
    return value


def parser():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("balance", help="API balance in credits (free)")

    def paid(name, help_):
        s = sub.add_parser(name, help=help_)
        s.add_argument("--max-credits", type=credit_cap, required=True, help="refuse above this price")
        s.add_argument("--dry-run", action="store_true", help="print request and price; send nothing paid")
        s.add_argument("--out", required=True, help="folder for <task_id>.* files")
        s.add_argument("--slug", required=True, help="asset name for task.json and the ledger")
        s.add_argument("--timeout", type=int, default=900, help="seconds to poll (default 900)")
        s.add_argument("--poll-interval", type=float, default=3.0)
        return s

    s = paid("image-to-model", "picture -> mesh (P series)")
    s.add_argument("--image", required=True, help="local PNG or JPEG (<= 20 MB, >= 256 px)")
    s.add_argument("--model", required=True, help="P1-20260311 or P2-20260801")
    s.add_argument("--face-limit", type=int, required=True)
    s.add_argument("--texture", dest="texture", action="store_true", default=True)
    s.add_argument("--no-texture", dest="texture", action="store_false")
    s.add_argument("--pbr", dest="pbr", action="store_true", default=False)
    s.add_argument("--no-pbr", dest="pbr", action="store_false")
    s.add_argument("--texture-quality", default="standard")
    s.add_argument("--model-seed", type=int)
    s.add_argument("--texture-seed", type=int)

    s = paid("rig-check", "is the model riggable (free)")
    s.add_argument("--task-id", required=True)

    s = paid("rig", "auto rig")
    s.add_argument("--task-id", required=True)
    s.add_argument("--rig-model", default=RIG_MODELS[0], choices=RIG_MODELS)
    s.add_argument("--rig-type", default="biped", choices=RIG_TYPES)
    s.add_argument("--spec", default="tripo", choices=RIG_SPECS)
    s.add_argument("--out-format", default="glb", choices=("glb", "fbx"))

    s = paid("retarget", "preset animation(s) on a rigged model")
    s.add_argument("--task-id", required=True, help="the rig task id")
    s.add_argument("--animation", action="append", required=True, help="e.g. preset:walk (repeat up to 5)")
    s.add_argument("--in-place", action="store_true", help="animate_in_place")
    s.add_argument("--out-format", default="glb", choices=("glb", "fbx"))

    s = sub.add_parser("status", help="one task's state (free)")
    s.add_argument("task_id")
    s = sub.add_parser("download", help="fetch an existing task's files (free)")
    s.add_argument("task_id")
    s.add_argument("--out", required=True)
    s.add_argument("--slug", required=True)
    return p


COMMANDS = {"balance": cmd_balance, "image-to-model": cmd_image_to_model, "rig-check": cmd_rig_check,
            "rig": cmd_rig, "retarget": cmd_retarget, "status": cmd_status, "download": cmd_download}


def main(argv=None, http=None, sleep=time.sleep):
    args = parser().parse_args(argv)
    try:
        key = costs.load_key("tripo")
    except costs.CostError as err:
        say("ERROR: %s" % err, err=True)
        return 1
    client = Client(key, http=http, sleep=sleep)
    try:
        return COMMANDS[args.cmd](client, args)
    except OutcomeUnknown as err:
        say("OUTCOME UNKNOWN: %s" % err, err=True)
        return 2
    except Refused as err:
        say("REFUSED: %s; nothing was sent" % err, err=True)
        return 1
    except (TripoError, costs.CostError, OSError) as err:
        say("ERROR: %s" % err, err=True)
        return 1
    except NetError as err:
        say("ERROR: network (%s)" % err, err=True)
        return 1


if __name__ == "__main__":
    sys.exit(main())
