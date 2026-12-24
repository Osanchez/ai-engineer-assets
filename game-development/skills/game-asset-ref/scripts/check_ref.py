#!/usr/bin/env python3
"""Acceptance checks for a 2D reference image before image-to-3D.

Needs Pillow and NumPy; SciPy is optional and makes it faster and more exact.
Prints PASS/FAIL/WARN per check with the measured value.
Exit codes: 0 pass, 2 fail, 1 error, 3 Pillow or NumPy missing (nothing checked).
With --fix-margin a margin-only miss is padded into <name>_padded.png and the
exit code is that file's result.
"""
import argparse
import os
import sys

try:
    import numpy as np
    from PIL import Image
except ImportError:  # reported by main(), so --help still works
    np = Image = None

try:
    from scipy import ndimage
except ImportError:  # pragma: no cover
    ndimage = None

# ---- thresholds (calibrated on six reference pictures already used for models) ----
BORDER_PX = 8              # width of the border strip sampled for the background
BG_MIN = 252               # border median per channel must be at least this
BG_MAX_STD = 6.0           # border per-channel standard deviation must be at most this
SUBJECT_DIFF = 24          # a pixel is "subject" if any channel is this far below white
SOFT_LOW, SOFT_HIGH = 6, 24  # "soft off-white" band (shadow / halo), in levels below 255
SHADOW_MAX_FRAC = 0.04     # soft band pixels outside the subject, as share of the image
SHADOW_DILATE = 6          # px around the subject not counted as shadow (antialiasing)
MARGIN_FAIL = 0.05         # any side margin under 5% fails
MARGIN_WARN = 0.10         # under 10% warns
# Margins are compared in whole pixels: a side passes when its empty rows/columns
# are at least floor(fraction * side length) (e.g. 57 px of 1152 for 5%).
SUBJECT_MIN = 0.50         # subject long side >= 50% of the image's matching side
MAIN_MIN_SHARE = 0.85      # largest component's share of the subject pixels
COMPONENT_MIN_FRAC = 0.002  # components smaller than this share of the image are ignored
MAP_SIZES = {(1024, 576), (1536, 864)}
FIX_MIN_PX = 8             # --fix-margin: every side needs at least this many empty px
FIX_MARGIN = 0.06          # --fix-margin: padded file has every side at least this share


def load(path):
    img = Image.open(path)
    img.load()
    if img.mode in ("RGBA", "LA", "P"):
        img = img.convert("RGBA")
        bg = Image.new("RGBA", img.size, (255, 255, 255, 255))
        img = Image.alpha_composite(bg, img)
    return np.asarray(img.convert("RGB")).astype(np.int16)


def label(mask):
    if ndimage is not None:
        lab, n = ndimage.label(mask)
        if n == 0:
            return []
        return list(np.bincount(lab.ravel())[1:])
    # fallback: coarse 4x4 grid flood fill
    small = mask[::4, ::4]
    seen = np.zeros_like(small, dtype=bool)
    sizes = []
    h, w = small.shape
    for y0, x0 in zip(*np.nonzero(small)):
        if seen[y0, x0]:
            continue
        stack, n = [(y0, x0)], 0
        seen[y0, x0] = True
        while stack:
            y, x = stack.pop()
            n += 1
            for yy, xx in ((y + 1, x), (y - 1, x), (y, x + 1), (y, x - 1)):
                if 0 <= yy < h and 0 <= xx < w and small[yy, xx] and not seen[yy, xx]:
                    seen[yy, xx] = True
                    stack.append((yy, xx))
        sizes.append(n * 16)
    return sizes


def dilate(mask, r):
    if ndimage is not None:
        return ndimage.binary_dilation(mask, iterations=r)
    out = mask.copy()
    for _ in range(r):
        m = out.copy()
        m[1:] |= out[:-1]; m[:-1] |= out[1:]
        m[:, 1:] |= out[:, :-1]; m[:, :-1] |= out[:, 1:]
        out = m
    return out


def check_object(px, results):
    h, w, _ = px.shape
    b = BORDER_PX
    border = np.concatenate([px[:b].reshape(-1, 3), px[-b:].reshape(-1, 3),
                             px[:, :b].reshape(-1, 3), px[:, -b:].reshape(-1, 3)])
    med = np.median(border, axis=0)
    std = border.std(axis=0)
    ok = bool((med >= BG_MIN).all() and (std <= BG_MAX_STD).all())
    results.append(("background", ok, "border median %s (min %d), std max %.1f (max %.1f)"
                    % ([int(v) for v in med], BG_MIN, std.max(), BG_MAX_STD)))

    darkness = 255 - px.min(axis=2)  # how far the darkest channel is below white
    subject = darkness >= SUBJECT_DIFF
    if not subject.any():
        results.append(("subject", False, "no subject found"))
        return None

    soft = (darkness >= SOFT_LOW) & (darkness < SOFT_HIGH) & ~dilate(subject, SHADOW_DILATE)
    frac = soft.mean()
    results.append(("shadow/halo", frac <= SHADOW_MAX_FRAC,
                    "soft off-white area outside subject %.1f%% (max %.1f%%)"
                    % (frac * 100, SHADOW_MAX_FRAC * 100)))

    # main object and its bounding box (small specks ignored)
    sizes = label(subject)
    min_px = COMPONENT_MIN_FRAC * h * w
    big = sorted([s for s in sizes if s >= min_px], reverse=True)
    total = float(sum(big)) or 1.0
    share = big[0] / total if big else 0.0
    results.append(("one object", share >= MAIN_MIN_SHARE,
                    "largest part %.0f%% of subject, %d parts over %.1f%% of image (min %.0f%%)"
                    % (share * 100, len(big), COMPONENT_MIN_FRAC * 100, MAIN_MIN_SHARE * 100)))

    ys, xs = np.nonzero(subject)
    top, bottom = ys.min() / h, (h - 1 - ys.max()) / h
    left, right = xs.min() / w, (w - 1 - xs.max()) / w
    mpx = {"top": ys.min(), "bottom": h - 1 - ys.max(),
           "left": xs.min(), "right": w - 1 - xs.max()}
    size = {"top": h, "bottom": h, "left": w, "right": w}

    desc_px = " [px t%d b%d l%d r%d]" % (mpx["top"], mpx["bottom"], mpx["left"], mpx["right"])

    def under(frac):
        return any(mpx[k] < int(frac * size[k]) for k in mpx)
    desc = "top %.1f%% bottom %.1f%% left %.1f%% right %.1f%%" % (
        top * 100, bottom * 100, left * 100, right * 100) + desc_px
    if under(MARGIN_FAIL):
        results.append(("margin", False, desc + " (fail under %d%%)" % (MARGIN_FAIL * 100)))
    elif under(MARGIN_WARN):
        results.append(("margin", "warn", desc + " (warn under %d%%)" % (MARGIN_WARN * 100)))
    else:
        results.append(("margin", True, desc))

    bh, bw = (ys.max() - ys.min() + 1) / h, (xs.max() - xs.min() + 1) / w
    fill = max(bh, bw)
    results.append(("subject size", fill >= SUBJECT_MIN,
                    "long side %.0f%% of image (min %.0f%%)" % (fill * 100, SUBJECT_MIN * 100)))
    return (int(ys.min()), int(ys.max()), int(xs.min()), int(xs.max()))


def pad_path(path):
    return os.path.splitext(path)[0] + "_padded.png"


def pad_image(px, bbox, out):
    """Copy the subject (plus FIX_MIN_PX empty px around it) unscaled and centred onto
    a larger pure white canvas with the same aspect ratio, every side >= FIX_MARGIN."""
    h, w, _ = px.shape
    y0, y1, x0, x1 = bbox
    e = FIX_MIN_PX
    crop = px[y0 - e:y1 + 1 + e, x0 - e:x1 + 1 + e]
    bh, bw = y1 - y0 + 1, x1 - x0 + 1
    H = h
    while True:
        W = int(round(H * w / float(h)))
        my, mx = (H - bh) // 2, (W - bw) // 2
        if (W >= w and my >= -(-FIX_MARGIN * H // 1) and mx >= -(-FIX_MARGIN * W // 1)
                and H - bh - my >= -(-FIX_MARGIN * H // 1)
                and W - bw - mx >= -(-FIX_MARGIN * W // 1)):
            break
        H += 1
    canvas = np.full((H, W, 3), 255, dtype=np.uint8)
    canvas[my - e:my + bh + e, mx - e:mx + bw + e] = crop.astype(np.uint8)
    Image.fromarray(canvas).save(out, "PNG")
    return W, H


def report(results):
    failed = False
    for name, ok, msg in results:
        tag = "WARN" if ok == "warn" else ("PASS" if ok else "FAIL")
        failed |= tag == "FAIL"
        print("%-4s %-13s %s" % (tag, name, msg))
    print("RESULT: %s" % ("FAIL" if failed else "PASS"))
    return failed


def main(argv=None):
    p = argparse.ArgumentParser(description="Check a 2D reference image.")
    p.add_argument("--image", required=True)
    p.add_argument("--type", required=True, choices=["item", "character", "map"])
    p.add_argument("--fix-margin", action="store_true",
                   help="item/character: if margin is the only failure and every side has "
                        ">= %d empty px, write <name>_padded.png and check that" % FIX_MIN_PX)
    args = p.parse_args(argv)
    if np is None:
        print("error: needs Pillow and NumPy (python3 -m pip install pillow numpy); "
              "the image was NOT checked", file=sys.stderr)
        return 3
    try:
        px = load(args.image)
    except Exception as exc:
        print("error: cannot open %s: %s" % (args.image, exc), file=sys.stderr)
        return 1

    results = []
    h, w, _ = px.shape
    bbox = None
    if args.type == "map":
        results.append(("dimensions", (w, h) in MAP_SIZES, "%dx%d" % (w, h)))
    else:
        results.append(("opens", True, "%dx%d" % (w, h)))
        bbox = check_object(px, results)

    failed = report(results)
    if not (failed and args.fix_margin and args.type != "map" and bbox):
        return 2 if failed else 0

    fails = [name for name, ok, _ in results if ok is False]
    y0, y1, x0, x1 = bbox
    edge = min(y0, h - 1 - y1, x0, w - 1 - x1)
    if fails != ["margin"]:
        print("FIX  margin: not padded (other checks failed: %s)"
              % ", ".join(f for f in fails if f != "margin"))
        return 2
    if edge < FIX_MIN_PX:
        print("FIX  margin: not padded (subject %d px from an edge, need %d)" % (edge, FIX_MIN_PX))
        return 2
    out = pad_path(args.image)
    if os.path.exists(out):
        print("FIX  margin: not padded (%s already exists; refusing to overwrite)" % out)
        return 2
    W, H = pad_image(px, bbox, out)
    print("FIX  margin: padded %dx%d -> %dx%d, original unchanged" % (w, h, W, H))
    print("padded: %s" % out)
    print("--- re-check %s" % out)
    results = [("opens", True, "%dx%d" % (W, H))]
    check_object(load(out), results)
    return 2 if report(results) else 0


if __name__ == "__main__":
    sys.exit(main())
