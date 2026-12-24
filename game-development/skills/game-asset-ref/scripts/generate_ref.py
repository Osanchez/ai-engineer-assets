#!/usr/bin/env python3
"""Generate a 2D reference image (item, character, map or icon) through OpenRouter.

Standard library only (Python 3.9+). The API key is read from the
OPENROUTER_API_KEY environment variable, else from the .env file in the folder you
run this from. The key is never printed or written anywhere.

The picture check needs Pillow and NumPy in the Python that runs this script, or in
the one named by REF_CHECK_PYTHON.
"""
import argparse
import base64
import json
import os
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request

API_URL = "https://openrouter.ai/api/v1/images"
ACTIVITY_URL = "https://openrouter.ai/activity"
TIMEOUT_S = 300
PNG_SIG = b"\x89PNG\r\n\x1a\n"
HERE = os.path.dirname(os.path.abspath(__file__))
CHECK_PY = os.path.expanduser(os.environ.get("REF_CHECK_PYTHON") or sys.executable)
CHECK_SCRIPT = os.path.join(HERE, "check_ref.py")
MAX_EDGE_3D = 1024  # some image-to-3D pipelines downsize to 1024, so more is wasted
MAX_RATIO = 3.0
sys.path.insert(0, HERE)
import costs  # noqa: E402  (key lookup, balance preflight, optional ledger)

FLUX = "black-forest-labs/flux.2-klein-4b"
GPT = "openai/gpt-image-2.6-sunburst"

CLEAN = (", at least 10% empty white margin on every side, nothing cropped, no floor "
         "shadow or reflection, no glow, flame, bloom or particles, no text")

WRAPPERS = {
    "item": (
        "Single isolated {subject}, 3/4 isometric front view, centered, studio flat "
        "neutral lighting, no harsh cast shadows, pure solid flat white #FFFFFF "
        "background, game asset concept art, clean unoccluded silhouette" + CLEAN
    ),
    "character": (
        "Full body character design of {subject}, standing in a symmetrical A-pose, "
        "arms slightly away from torso, legs shoulder-width apart, facing straight "
        "forward, flat studio lighting, no floor shadow, pure solid flat white #FFFFFF "
        "background, clean unoccluded silhouette" + CLEAN + ", no wings, no handheld items"
    ),
    "map": (
        "Game level design layout draft of {subject}, clean architectural blockout, "
        "clear playable pathways, distinct elevation zones and cover points, readable "
        "spatial flow, crisp overhead isometric concept diagram, minimal clutter"
    ),
    # On-screen display icon: one style line shared by the whole set; the prompt names
    # only the subject. Flat magenta #FF00FF key background, removed
    # afterwards by a chroma key (keep magenta out of the subject).
    "icon": (
        "Modern mobile game UI icon of {subject}. Single object, centered, filling about "
        "80% of the square, simple bold readable silhouette, crisp clean edges, smooth "
        "vector-like shapes with subtle soft gradient shading and one small highlight, "
        "vibrant saturated colours, premium polished game interface style. No outline "
        "stroke, no black border, no text, no letters, no numbers, not an emoji, no face, "
        "no background scene, no ground, no drop shadow, no glow, no sparkles. Background: "
        "perfectly flat solid pure magenta #FF00FF filling the whole image edge to edge, "
        "no gradient, no vignette; no magenta, pink or purple anywhere on the object"
    ),
    # --style glyph: flat white pictogram for a dark icon box. Flat black #000000
    # background: the cut-out turns brightness into alpha, so a white shape keys cleanly.
    "icon_glyph": (
        "Flat white pictogram icon of {subject}. One single solid pure white #FFFFFF "
        "shape, bold simple silhouette like a game HUD glyph or a road sign "
        "symbol, thick even stroke weight, slightly squared corners, details shown as "
        "cut-out negative space, readable at 32 pixels, centered, filling about 75% of "
        "the image. Flat 2D, no gradients, no grey, no shading, no gloss, no outline in "
        "another colour, no shadow, no glow, no 3D, no text, no letters, no numbers. "
        "Background: perfectly flat solid pure black #000000 filling the whole image "
        "edge to edge, no frame, no box, no border, no vignette"
    ),
}


def fail(msg, code=1):
    print("error: " + msg, file=sys.stderr)
    sys.exit(code)


def parse_size(text):
    try:
        w, h = (int(v) for v in text.lower().split("x"))
    except ValueError:
        fail("--size must be WxH, e.g. 768x1024")
    if w <= 0 or h <= 0 or w % 16 or h % 16:
        fail("--size %s: width and height must be positive multiples of 16" % text)
    if max(w, h) / float(min(w, h)) > MAX_RATIO:
        fail("--size %s: ratio is over 3:1" % text)
    return w, h


def route(args):
    """Return the request fields (minus prompt) for the chosen type and preset."""
    if args.type == "item":
        size = (768, 768) if args.detail == "simple" else (1024, 1024)
        if args.detail == "hero":
            fields = {"model": GPT, "quality": "high"}
        else:
            fields = {"model": FLUX}
    elif args.type == "character":
        size = (768, 1024)
        fields = {"model": GPT, "quality": "high"}
    elif args.type == "icon":
        size = (1024, 1024)
        fields = {"model": GPT, "quality": "high"}
    elif args.final:
        size = (1536, 864)
        fields = {"model": GPT, "quality": "high"}
    else:
        size = (1024, 576)
        fields = {"model": GPT, "quality": "medium"}
    if args.size:
        size = parse_size(args.size)
        if args.type != "map" and max(size) > MAX_EDGE_3D:
            fail("--size %s: %s images are at most %d on the long edge "
                 "for image-to-3D" % (args.size, args.type, MAX_EDGE_3D))
    fields["size"] = "%dx%d" % size
    return fields


def build_body(args):
    wrapper = "icon_glyph" if args.type == "icon" and args.style == "glyph" else args.type
    body = {"prompt": WRAPPERS[wrapper].format(subject=args.prompt.strip())}
    body.update(route(args))
    body["output_format"] = "png"
    return body


def find_key():
    """Key or None; stops when .env may not be read."""
    try:
        return costs.load_key("openrouter")
    except costs.CostError as err:
        fail(str(err))


def run_preflight(body, key, allow_unknown, estimate=None):
    """`estimate` in usd, else the median of past ledger entries, else unknown."""
    if estimate is None:
        estimate = costs.image_estimate(body["model"], body["size"])
    ok, _ = costs.preflight("openrouter", estimate, "usd", allow_unknown, key=key)
    return ok


def log_cost(args, body, cost, status, path, note=None):
    costs.record("image", "%s picture: %s" % (args.type, args.prompt.strip()[:80]), "openrouter",
                 body["model"], cost, "usd", status, path,
                 "size=%s%s" % (body["size"], "; " + note if note else ""))


class PaidCallError(Exception):
    """The request was sent, but no usable picture came back. Never resent."""


def post(body, key):
    req = urllib.request.Request(
        API_URL,
        data=json.dumps(body).encode("utf-8"),
        headers={"Authorization": "Bearer " + key,
                 "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.build_opener(costs.NoRedirect).open(req, timeout=TIMEOUT_S) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            payload = json.loads(exc.read().decode("utf-8", "replace"))
            err = payload.get("error", payload)
            detail = err.get("message", "") if isinstance(err, dict) else str(err)
        except Exception:
            pass
        raise PaidCallError("HTTP %s from OpenRouter: %s"
                            % (exc.code, costs.redact(detail or exc.reason, key)))
    except costs.LOST_ANSWER as exc:
        raise PaidCallError("no complete answer from OpenRouter (%s); the outcome is unknown and the "
                            "call may be billed" % costs.redact(getattr(exc, "reason", exc), key))
    try:
        return json.loads(raw.decode("utf-8"))
    except ValueError:
        raise PaidCallError("OpenRouter returned a non-JSON response")


def fetch_url(url, key):
    """The picture behind a result url. No key is sent."""
    try:
        parts = urllib.parse.urlparse(url)
        allowed = isinstance(url, str) and parts.scheme == "https" and bool(parts.hostname)
    except (ValueError, AttributeError, TypeError):
        allowed = False
    if not allowed:
        raise PaidCallError("refusing an image url that is not https")
    try:
        with urllib.request.build_opener(costs.HttpsRedirect).open(url, timeout=TIMEOUT_S) as resp:
            return resp.read()
    except costs.LOST_ANSWER as exc:
        raise PaidCallError("the picture was made but not downloaded (%s); fetch it by hand from %s"
                            % (costs.redact(getattr(exc, "reason", exc), key), costs.redact(url, key)))


def extract_image(result, key):
    data = result.get("data") if isinstance(result, dict) else None
    if not isinstance(data, list) or not data or not isinstance(data[0], dict):
        raise PaidCallError("response has no data[0] image entry")
    item = data[0]
    if item.get("b64_json"):
        try:
            b64 = item["b64_json"]
            if b64.startswith("data:") and "," in b64:
                b64 = b64.split(",", 1)[1]
            return base64.b64decode(b64)
        except (AttributeError, ValueError, TypeError):
            raise PaidCallError("data[0].b64_json is not valid base64")
    if item.get("url"):
        return fetch_url(item["url"], key)
    raise PaidCallError("data[0] has neither b64_json nor url")


def extract_cost(result):
    """The reported cost in usd, or None."""
    if not isinstance(result, dict):
        return None
    usage = result.get("usage") if isinstance(result.get("usage"), dict) else {}
    for value in (usage.get("cost"), usage.get("total_cost"), result.get("cost")):
        try:
            cost = float(value)
        except (TypeError, ValueError):
            continue
        if 0 <= cost < float("inf"):
            return cost
    return None


def sniff_ext(img):
    if img.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if img[:4] == b"RIFF" and img[8:12] == b"WEBP":
        return ".webp"
    if img[:6] in (b"GIF87a", b"GIF89a"):
        return ".gif"
    return ".bin"


def run_check(path, asset_type):
    """Return (check_ref.py exit code, padded path or None); code None when skipped.

    Runs with --fix-margin: a margin-only miss is padded free into <name>_padded.png."""
    sys.stdout.flush()
    try:
        proc = subprocess.run([CHECK_PY, CHECK_SCRIPT, "--image", path, "--type", asset_type,
                               "--fix-margin"], stdout=subprocess.PIPE, universal_newlines=True)
    except OSError:
        print("check: SKIPPED (cannot run %s); the image was NOT checked" % CHECK_PY)
        return None, None
    sys.stdout.write(proc.stdout)
    if proc.returncode == 3:
        print("check: SKIPPED (Pillow or NumPy missing); the image was NOT checked")
        return None, None
    padded = None
    for line in proc.stdout.splitlines():
        if line.startswith("padded: "):
            padded = line[len("padded: "):].strip()
    return proc.returncode, padded


def main(argv=None):
    p = argparse.ArgumentParser(description="Generate a 2D reference image via OpenRouter.")
    p.add_argument("--type", required=True, choices=["item", "character", "map", "icon"])
    p.add_argument("--prompt", required=True, help="subject description")
    p.add_argument("--out", required=True, help="output .png path")
    p.add_argument("--detail", choices=["simple", "full", "hero"],
                   help="item only: simple 768x768, full 1024x1024 (default), both FLUX; "
                        "hero 1024x1024 GPT quality high")
    p.add_argument("--style", choices=["glossy", "glyph"],
                   help="icon only: glossy (default, magenta background) or glyph "
                        "(flat white pictogram, black background)")
    p.add_argument("--final", action="store_true",
                   help="map only: 1536x864 quality high (default draft 1024x576 medium)")
    p.add_argument("--size", help="override size WxH (multiples of 16, ratio <= 3:1)")
    p.add_argument("--dry-run", action="store_true", help="print the request body, balance and estimate; send nothing paid")
    p.add_argument("--estimate", type=float, metavar="USD",
                   help="expected cost from the model's price page (default: the median of "
                        "past ledger entries, if any)")
    p.add_argument("--force", action="store_true", help="overwrite an existing --out")
    p.add_argument("--allow-unknown-balance", action="store_true",
                   help="go ahead when the OpenRouter balance cannot be read")
    args = p.parse_args(argv)

    if args.detail and args.type != "item":
        fail("--detail is only valid with --type item")
    if args.style and args.type != "icon":
        fail("--style is only valid with --type icon")
    if args.final and args.type != "map":
        fail("--final is only valid with --type map")
    if args.estimate is not None and not 0 <= args.estimate < float("inf"):
        fail("--estimate must be a number of at least 0")
    if not args.prompt.strip():
        fail("--prompt is empty")
    out = os.path.abspath(os.path.expanduser(args.out))
    if not out.lower().endswith(".png"):
        fail("--out must end in .png")

    body = build_body(args)
    if args.dry_run:
        print(json.dumps(body, indent=2))
        print("out: " + out)
        run_preflight(body, find_key(), args.allow_unknown_balance, args.estimate)
        print("DRY RUN: no request sent")
        return 0

    if os.path.exists(out) and not args.force:
        fail("%s already exists; pass --force to overwrite" % out)

    key = find_key()
    if not key:
        fail("no OpenRouter API key found. Set OPENROUTER_API_KEY in the environment "
             "or in the .env file of the folder you run this from.")
    if not run_preflight(body, key, args.allow_unknown_balance, args.estimate):
        fail("preflight refused; nothing was sent")
    try:
        costs.prepare_output(out)
    except costs.CostError as err:
        fail(str(err))
    cost = None
    try:
        result = post(body, key)
        cost = extract_cost(result)
        img = extract_image(result, key)
    except PaidCallError as err:
        log_cost(args, body, cost, "failed", None, str(err)[:200])
        fail("%s (not retried; a retry can bill again). Check %s first" % (err, ACTIVITY_URL))
    cost_line = "cost: " + ("$%s" % cost if cost is not None else "not reported")

    if not img.startswith(PNG_SIG):
        # Paid for: keep it beside --out with its real extension, report failure.
        alt = costs.write_unused(os.path.splitext(out)[0] + sniff_ext(img), img)
        print("model: " + body["model"])
        print(cost_line)
        log_cost(args, body, cost, "failed", alt, "billed but not a PNG")
        fail("returned image is not a PNG; kept as %s" % alt, 2)

    with open(out, "wb") as fh:
        fh.write(img)
    print("saved: " + out)
    print("model: " + body["model"])
    print(cost_line)
    log_cost(args, body, cost, "ok", out)

    if args.type == "map":
        return 0
    if args.type == "icon":
        print("check: SKIPPED here (magenta or black key background, not white); the image was NOT "
              "checked. Remove the background, then look at the result.")
        return 0
    code, padded = run_check(out, args.type)
    if code is None:
        return 0
    if code != 0:
        print("check: FAILED (exit %d); image kept at %s" % (code, out), file=sys.stderr)
        return 2
    if padded:
        print("check: PASSED after free margin padding; use %s (not %s)" % (padded, out))
    else:
        print("check: PASSED; use %s" % out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
