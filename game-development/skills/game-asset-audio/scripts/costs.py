#!/usr/bin/env python3
"""Balance checks, estimates and an optional cost ledger for paid generation services.

Standard library only (Python 3.9+). Supports OpenRouter, ElevenLabs, Fish Audio and
Tripo. Balance checks are free, read-only GET requests.

Keys come from the environment, else from the .env file in the folder you run this
from (parsed, never sourced). COSTS_ENV_FILE names another file. A key is never
printed, logged or written.

Commands:
  balance   print the balance of every provider that has a key
  estimate  show balance, estimated cost and what would be left; sends nothing paid
  add       append one entry to the ledger
  report    ledger totals by provider and kind

The ledger is off until you choose a file: set COSTS_LEDGER=path/to/ledger.jsonl or
pass --ledger. It is append only, one JSON object per line.
"""
import argparse
import contextlib
import datetime
import http.client
import json
import math
import os
import re
import stat
import statistics
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import uuid

try:
    import fcntl
except ImportError:  # Windows: entries are still appended, without a lock
    fcntl = None

PROVIDERS = ("openrouter", "elevenlabs", "fish", "tripo", "local")
KINDS = ("image", "mesh", "sfx", "music", "voice", "other")
HOSTS = {
    "openrouter": "https://openrouter.ai",
    "elevenlabs": "https://api.elevenlabs.io",
    "fish": "https://api.fish.audio",
    "tripo": "https://openapi.tripo3d.ai",
}
KEY_VARS = {"openrouter": "OPENROUTER_API_KEY", "elevenlabs": "ELEVENLABS_API_KEY",
            "fish": "FISH_AUDIO_API_KEY", "tripo": "TRIPO_API_KEY"}
LABELS = {"openrouter": "OpenRouter", "elevenlabs": "ElevenLabs",
          "fish": "Fish Audio", "tripo": "Tripo", "local": "Local"}
UNITS = {"openrouter": "usd", "elevenlabs": "credits", "fish": "usd", "tripo": "credits",
         "local": "usd"}
OPENROUTER_FLOOR = 0.25  # usd; never start a paid OpenRouter call below this
KEY_RE = re.compile(r"[\x21-\x7e]+")  # printable ASCII without spaces
# What a request can raise when no complete answer arrives (HTTPError is an answer).
LOST_ANSWER = (OSError, http.client.HTTPException)


class CostError(Exception):
    pass


def now_iso():
    return datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _num(v):
    try:
        n = float(v)
    except (TypeError, ValueError):
        return None
    return n if math.isfinite(n) else None


def redact(text, key):
    """Text from a server, without the key."""
    return str(text).replace(key, "[redacted]") if key else str(text)


def fmt(amount, unit):
    if amount is None:
        return "unknown"
    return "$%.4f" % amount if unit == "usd" else "%g credits" % amount


# ---------------------------------------------------------------- keys

def _env_file_values(path):
    if os.name == "posix" and os.stat(path).st_mode & (stat.S_IRWXG | stat.S_IRWXO):
        raise CostError("refusing to read %s: other users can access it (run: chmod 600 %s)"
                        % (path, path))
    values = {}
    with open(path, "r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            if line.startswith("export "):
                line = line[len("export "):]
            name, _, value = line.partition("=")
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
                value = value[1:-1]
            values[name.strip()] = value
    return values


def load_key(provider):
    """Key or None. Never printed, not even when it is malformed."""
    var = KEY_VARS[provider]
    key = os.environ.get(var, "").strip()
    env_path = os.environ.get("COSTS_ENV_FILE") or os.path.join(os.getcwd(), ".env")
    if not key and os.path.isfile(env_path):
        key = _env_file_values(env_path).get(var, "").strip()
    if key and not KEY_RE.fullmatch(key):
        raise CostError("%s contains a space, a control character or a non-ASCII character; "
                        "set it again (its value is not shown)" % var)
    return key or None


# ---------------------------------------------------------------- safe requests and files

class NoRedirect(urllib.request.HTTPRedirectHandler):
    """For every request that carries a key: the key must not reach another address."""

    def redirect_request(self, *a, **k):
        return None


class HttpsRedirect(urllib.request.HTTPRedirectHandler):
    """For downloads without a key: follow a redirect only to https."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urllib.parse.urlparse(newurl).scheme != "https":
            return None
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def prepare_output(path):
    """Create the folder for `path` and prove it takes a file. Call before paying."""
    folder = os.path.dirname(os.path.abspath(path))
    try:
        os.makedirs(folder, exist_ok=True)
        with tempfile.TemporaryFile(dir=folder) as fh:
            fh.write(b"x")
        if os.path.lexists(path):
            with open(path, "r+b"):
                pass
    except OSError as err:
        raise CostError("cannot write to %s (%s); nothing was sent" % (path, err.strerror or err))


def write_unused(path, data):
    """Write to `path`, or to name_2, name_3 ... when it is taken. Returns the path used."""
    root, ext = os.path.splitext(path)
    n = 1
    while True:
        target = path if n == 1 else "%s_%d%s" % (root, n, ext)
        try:
            with open(target, "xb") as fh:
                fh.write(data)
            return target
        except FileExistsError:
            n += 1


# ---------------------------------------------------------------- balances


def _host(provider, base=None):
    override = base or os.environ.get("COSTS_TEST_BASE_URL")
    if override:
        p = urllib.parse.urlparse(override)
        if p.scheme != "http" or p.hostname not in ("127.0.0.1", "localhost"):
            raise CostError("test base url must be an http://127.0.0.1 server")
        return override.rstrip("/")
    return HOSTS[provider]


def _get(provider, path, key, base=None, timeout=20):
    """(status, parsed JSON or None). Status 0 means a network error."""
    headers = {"Accept": "application/json", "User-Agent": "game-asset-costs/1"}
    if provider == "elevenlabs":
        headers["xi-api-key"] = key
    else:
        headers["Authorization"] = "Bearer " + key
    req = urllib.request.Request(_host(provider, base) + path, headers=headers, method="GET")
    try:
        with urllib.request.build_opener(NoRedirect).open(req, timeout=timeout) as resp:
            raw = resp.read()
            status = resp.status
    except urllib.error.HTTPError as err:
        return err.code, None
    except LOST_ANSWER:
        return 0, None
    try:
        return status, json.loads(raw.decode("utf-8"))
    except ValueError:
        return status, None


def _bal(provider, amount=None, limit=None, note=None):
    return {"provider": provider, "label": LABELS[provider],
            "amount": None if amount is None else round(amount, 6), "unit": UNITS[provider],
            "limit": limit, "note": note}


def _failed_note(status, what):
    if status == 0:
        return "could not reach %s (network error)" % what
    return "%s answered HTTP %d" % (what, status)


def _data(reply):
    d = reply.get("data") if isinstance(reply, dict) else None
    return d if isinstance(d, dict) else {}


def check_balance(provider, key=None, base=None):
    """Read-only balance check. Returns a balance dict; HTTP errors become a note."""
    if provider == "local":
        return _bal("local", 0, note="local runs cost nothing")
    if provider not in KEY_VARS:
        raise CostError("unknown provider %s" % provider)
    key = key or load_key(provider)
    if not key:
        return _bal(provider, note="%s is not set, so the balance cannot be checked"
                    % KEY_VARS[provider])
    if provider == "openrouter":
        s1, credits = _get(provider, "/api/v1/credits", key, base)
        s2, keyinfo = _get(provider, "/api/v1/key", key, base)
        amounts, notes, limit = [], [], None
        total = _num(_data(credits).get("total_credits"))
        if s1 == 200 and total is not None:
            amounts.append(total - (_num(_data(credits).get("total_usage")) or 0))
        else:
            notes.append("account credits not readable (" + _failed_note(s1, "/credits") + ")")
        if s2 == 200 and _data(keyinfo):
            limit = _num(_data(keyinfo).get("limit"))
            rem = _num(_data(keyinfo).get("limit_remaining"))
            if rem is not None:
                amounts.append(rem)
                notes.append("key spending limit has $%.4f left" % rem)
        else:
            notes.append("key limit not readable (" + _failed_note(s2, "/key") + ")")
        return _bal(provider, min(amounts) if amounts else None, limit, "; ".join(notes) or None)
    if provider == "elevenlabs":
        s, d = _get(provider, "/v1/user/subscription", key, base)
        d = d if isinstance(d, dict) else {}
        limit = _num(d.get("character_limit"))
        if s == 200 and limit is not None:
            return _bal(provider, limit - (_num(d.get("character_count")) or 0), limit,
                        redact("plan %s" % d.get("tier"), key) if d.get("tier") else None)
        if s in (401, 403):
            return _bal(provider, note="the ElevenLabs key is invalid or lacks the user_read "
                        "permission; check 'User: Read' for this key in ElevenLabs settings "
                        "> API keys")
        return _bal(provider, note=_failed_note(s, "ElevenLabs"))
    if provider == "fish":
        s, d = _get(provider, "/wallet/self/api-credit", key, base)
        credit = _num(d.get("credit")) if isinstance(d, dict) else None
        if s == 200 and credit is not None:
            return _bal(provider, credit)
        if s in (401, 403):
            return _bal(provider, note="the Fish Audio key is invalid or lacks the billing:read "
                        "permission; check it in Fish Audio's API key settings")
        return _bal(provider, note=_failed_note(s, "Fish Audio"))
    s, d = _get(provider, "/v3/account/balance", key, base)
    amount = _num(_data(d).get("balance"))
    if s == 200 and amount is not None:
        return _bal(provider, amount, note="API account, separate from Tripo Studio website credits")
    return _bal(provider, note=_failed_note(s, "Tripo"))


# ---------------------------------------------------------------- ledger (optional)

def ledger_path():
    """The ledger the user chose, or None when none is set."""
    path = os.environ.get("COSTS_LEDGER", "").strip()
    return os.path.abspath(os.path.expanduser(path)) if path else None


def rel_file(path):
    """A path for the ledger: relative to the working folder, else the file name only."""
    if not path:
        return None
    try:
        rel = os.path.relpath(os.path.abspath(path))
    except ValueError:  # another drive on Windows
        return os.path.basename(path)
    return os.path.basename(path) if rel.split(os.sep)[0] == ".." else rel


def read_ledger():
    path = ledger_path()
    if not path or not os.path.exists(path):
        return []
    out = []
    with open(path, "r", encoding="utf-8") as fh:
        for line in fh:
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if isinstance(entry, dict):
                out.append(entry)
    return out


def make_entry(kind, what, provider, model=None, cost=None, unit="usd", status="ok",
               file=None, note=None):
    for name, value, allowed in (("kind", kind, KINDS), ("provider", provider, PROVIDERS),
                                 ("unit", unit, ("usd", "credits")),
                                 ("status", status, ("ok", "failed"))):
        if value not in allowed:
            raise CostError("%s must be one of %s" % (name, ", ".join(allowed)))
    if cost is not None:
        cost = _num(cost)
        if cost is None or cost < 0:
            raise CostError("cost must be a number of at least 0")
    return {"id": uuid.uuid4().hex, "at": now_iso(), "kind": kind, "what": what,
            "provider": provider, "model": model, "cost": cost, "unit": unit,
            "status": status, "file": rel_file(file), "note": note}


def append(entry):
    """Append one entry under a lock. Raises CostError when no ledger is set."""
    path = ledger_path()
    if not path:
        raise CostError("no ledger chosen; set COSTS_LEDGER or pass --ledger")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a", encoding="utf-8") as fh:
        if fcntl:
            fcntl.flock(fh, fcntl.LOCK_EX)  # released when the file closes
        fh.write(json.dumps(entry) + "\n")
        fh.flush()
        os.fsync(fh.fileno())
    return entry


def record(*args, **kwargs):
    """Append an entry if a ledger is set. Never raises: a paid-for file must not be
    lost over bookkeeping."""
    if not ledger_path():
        return None
    try:
        return append(make_entry(*args, **kwargs))
    except Exception as exc:
        print("WARNING: could not write the cost ledger (%s); add the entry by hand with "
              "costs.py add" % exc.__class__.__name__, file=sys.stderr)
        return None


# ---------------------------------------------------------------- estimates

SIZE_RE = re.compile(r"size=(\d+x\d+)")


def image_estimate(model, size):
    """Median cost of past OpenRouter ledger entries with this model and size, or None."""
    costs = []
    for e in read_ledger():
        m = SIZE_RE.search(e.get("note") or "")
        if (e.get("provider") == "openrouter" and e.get("model") == model and m
                and m.group(1) == size and e.get("unit") == "usd" and e.get("cost") is not None):
            costs.append(e["cost"])
    return statistics.median(costs) if costs else None


def preflight(provider, estimate, unit, allow_unknown, key=None, base=None):
    """Print balance, estimate and what is left. Returns (ok, balance dict)."""
    bal = check_balance(provider, key=key, base=base)
    amount = bal["amount"]
    comparable = amount is not None and estimate is not None and bal["unit"] == unit
    print("PREFLIGHT %s" % LABELS[provider])
    print("  balance: %s%s" % (fmt(amount, bal["unit"]),
                               " (%s)" % bal["note"] if bal["note"] else ""))
    print("  estimated cost: %s" % fmt(estimate, unit))
    print("  left after: %s" % (fmt(amount - estimate, unit) if comparable else "unknown"))
    if amount is None:
        if allow_unknown:
            print("  BALANCE UNKNOWN: continuing because --allow-unknown-balance was given")
            return True, bal
        print("  BALANCE UNKNOWN: refusing. Check it by hand, then rerun with "
              "--allow-unknown-balance to go ahead")
        return False, bal
    if provider == "openrouter" and amount < OPENROUTER_FLOOR:
        print("  REFUSED: OpenRouter balance is below $%.2f" % OPENROUTER_FLOOR)
        return False, bal
    if comparable and amount < estimate:
        print("  REFUSED: balance is below the estimated cost")
        return False, bal
    print("  OK: balance covers the estimate" if comparable
          else "  OK: balance is readable, but the cost is not known in advance")
    return True, bal


# ---------------------------------------------------------------- CLI

def cmd_balance(a):
    for p in [a.provider] if a.provider else list(KEY_VARS):
        b = check_balance(p)
        print("%-12s %-18s%s" % (b["label"], fmt(b["amount"], b["unit"]),
                                 "  " + b["note"] if b["note"] else ""))
    return 0


def cmd_estimate(a):
    cost = a.cost
    if cost is None and a.model and a.size:
        cost = image_estimate(a.model, a.size)
    elif cost is not None and (_num(cost) is None or cost < 0):
        raise CostError("cost must be a number of at least 0")
    ok, _ = preflight(a.provider, cost, UNITS[a.provider], False)
    return 0 if ok else 1


def cmd_add(a):
    e = append(make_entry(a.kind, a.what, a.provider, a.model, a.cost,
                          a.unit or UNITS[a.provider], a.status, a.file, a.note))
    print("added %s" % e["id"])
    return 0


def cmd_report(_args):
    if not ledger_path():
        raise CostError("no ledger chosen; set COSTS_LEDGER or pass --ledger")
    entries = read_ledger()
    print("entries: %d" % len(entries))
    for field in ("provider", "kind"):
        print("\nby %s:" % field)
        groups = {}
        for e in entries:
            g = groups.setdefault(str(e.get(field)), {"usd": 0.0, "credits": 0.0, "n": 0, "unknown": 0})
            g["n"] += 1
            if e.get("cost") is None:
                g["unknown"] += 1
            else:
                g["credits" if e.get("unit") == "credits" else "usd"] += e["cost"]
        for name, g in sorted(groups.items()):
            print("  %-12s %3d  $%.4f  %g credits  (%d without a cost)"
                  % (name, g["n"], g["usd"], g["credits"], g["unknown"]))
    return 0


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    paid = tuple(KEY_VARS)
    s = sub.add_parser("balance", help="check balances (free)")
    s.add_argument("--provider", choices=paid)
    s = sub.add_parser("estimate", help="balance against an estimated cost (free)")
    s.add_argument("--provider", required=True, choices=paid)
    s.add_argument("--cost", type=float, help="expected cost in the provider's unit "
                   "(usd for openrouter and fish, credits for elevenlabs and tripo)")
    s.add_argument("--model", help="with --size: median of past ledger entries for an image model")
    s.add_argument("--size", help="WxH")
    s.add_argument("--ledger", help="ledger file (default: COSTS_LEDGER)")
    s = sub.add_parser("add", help="append one ledger entry")
    s.add_argument("--kind", required=True, choices=KINDS)
    s.add_argument("--what", required=True)
    s.add_argument("--provider", required=True, choices=PROVIDERS)
    s.add_argument("--model")
    s.add_argument("--cost", type=float, help="omit when not known; never guess")
    s.add_argument("--unit", choices=["usd", "credits"], help="default: the provider's unit")
    s.add_argument("--status", default="ok", choices=["ok", "failed"])
    s.add_argument("--file")
    s.add_argument("--note")
    s.add_argument("--ledger", help="ledger file (default: COSTS_LEDGER)")
    s = sub.add_parser("report", help="ledger totals")
    s.add_argument("--ledger", help="ledger file (default: COSTS_LEDGER)")
    a = p.parse_args(argv)
    if getattr(a, "ledger", None):
        os.environ["COSTS_LEDGER"] = a.ledger
    try:
        return {"balance": cmd_balance, "estimate": cmd_estimate, "add": cmd_add,
                "report": cmd_report}[a.cmd](a)
    except (CostError, OSError) as err:
        print("ERROR: %s" % err, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
