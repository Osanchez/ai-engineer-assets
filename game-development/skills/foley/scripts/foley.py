#!/usr/bin/env python3
"""Turn one local recording into game-ready one-shot variants and a report.

Needs Python 3.9+ and the ffmpeg and ffprobe commands. Uses no network.
Usage: foley.py INPUT NEW_FOLDER --style creature|object|analyze
"""
import argparse
from array import array
import cmath
import hashlib
import itertools
import json
import math
from pathlib import Path
import random
import shutil
import subprocess
import sys
import wave

RATE = 48000
MIN_SECONDS, MAX_SECONDS = 0.08, 30.0
FADE_IN, FADE_OUT = 0.002, 0.010
REFERENCE_PEAK = 10 ** (-6 / 20)
MAX_REFERENCE_GAIN = 10 ** (30 / 20)
KNEE, CEILING = 0.60, 0.86
FLOOR_DB = -120.0
FFT_SIZE = 2048
TIME_SLICES = 20
BANDS = (("sub", 20, 120), ("low", 120, 500), ("mid", 500, 2000),
         ("presence", 2000, 6000), ("air", 6000, 20000))


class FoleyError(Exception):
    """A problem the person running the script can act on."""


# --- small signal toolkit: every function takes and returns a list of floats

def db(value):
    return max(FLOOR_DB, 20 * math.log10(value)) if value > 0 else FLOOR_DB


def rms(x):
    return math.sqrt(sum(v * v for v in x) / len(x)) if len(x) else 0.0


def peak(x):
    return max(max(x), -min(x)) if len(x) else 0.0


def biquad(x, coefficients):
    b0, b1, b2, a1, a2 = coefficients
    s1 = s2 = 0.0
    out = []
    for v in x:
        y = b0 * v + s1
        s1 = b1 * v - a1 * y + s2
        s2 = b2 * v - a2 * y
        out.append(y)
    return out


def eq(x, kind, hz, q=0.707, gain_db=0.0):
    """Second-order filter: lowpass, highpass, bandpass, peak, lowshelf or highshelf."""
    w = 2 * math.pi * hz / RATE
    c, alpha = math.cos(w), math.sin(w) / (2 * q)
    amp = 10 ** (gain_db / 40)
    if kind == "lowpass":
        b, a = ((1 - c) / 2, 1 - c, (1 - c) / 2), (1 + alpha, -2 * c, 1 - alpha)
    elif kind == "highpass":
        b, a = ((1 + c) / 2, -1 - c, (1 + c) / 2), (1 + alpha, -2 * c, 1 - alpha)
    elif kind == "bandpass":
        b, a = (alpha, 0.0, -alpha), (1 + alpha, -2 * c, 1 - alpha)
    elif kind == "peak":
        b = (1 + alpha * amp, -2 * c, 1 - alpha * amp)
        a = (1 + alpha / amp, -2 * c, 1 - alpha / amp)
    else:
        # The two shelves mirror each other: flip the sign of the cosine terms.
        s = 1 if kind == "lowshelf" else -1
        r = 2 * math.sqrt(amp) * alpha
        up, down = amp + 1, amp - 1
        b = (amp * (up - s * down * c + r), s * 2 * amp * (down - s * up * c),
             amp * (up - s * down * c - r))
        a = (up + s * down * c + r, -s * 2 * (down + s * up * c), up + s * down * c - r)
    return biquad(x, [v / a[0] for v in b] + [a[1] / a[0], a[2] / a[0]])


def shift(x, semitones, window_s):
    """Change pitch but not timing: two crossfaded read heads slide over the input."""
    ratio = 2 ** (semitones / 12)
    size = window_s * RATE
    step = (1 - ratio) / size
    last = len(x) - 1
    out = []
    phase = 0.0
    for n in range(len(x)):
        total = 0.0
        for head in (phase, (phase + 0.5) % 1.0):
            position = n + (0.5 - head) * size
            if 0 <= position < last:
                i = int(position)
                f = position - i
                total += (x[i] + (x[i + 1] - x[i]) * f) * math.sin(math.pi * head) ** 2
        out.append(total)
        phase = (phase + step) % 1.0
    return out


def follow(x, attack_s, release_s):
    """Envelope follower."""
    up, down = (1 - math.exp(-1 / (t * RATE)) for t in (attack_s, release_s))
    level = 0.0
    out = []
    for v in x:
        v = abs(v)
        level += (v - level) * (up if v > level else down)
        out.append(level)
    return out


def drive(x, amount):
    """Saturate relative to the signal's own peak, so quiet input behaves the same."""
    top = peak(x) or 1.0
    return [top * math.tanh(amount * v / top) / math.tanh(amount) for v in x]


def mix(*layers):
    """Sum (signal, gain in dB) pairs. Each signal is first set to equal RMS."""
    scaled = [(x, 10 ** (gain / 20) / (rms(x) or 1.0)) for x, gain in layers]
    return [sum(x[n] * g for x, g in scaled) for n in range(len(scaled[0][0]))]


# --- recipes: every one keeps the timing of the performance

def brute(x):
    main = shift(x, -7, 0.050)
    under = eq(shift(x, -14, 0.070), "lowpass", 350)
    y = drive(mix((main, 0), (under, -4)), 1.8)
    return eq(eq(y, "lowshelf", 160, gain_db=5), "highshelf", 2500, gain_db=-9)


def rasp(x):
    rng = random.Random(1)
    voice = shift(x, -2, 0.035)
    # A throat flutters unevenly: pick a new rate and depth on every cycle.
    rough, phase, rate, depth = [], 0.0, 60.0, 0.7
    for v in voice:
        rough.append(v * (1 - depth * (0.5 - 0.5 * math.cos(2 * math.pi * phase))))
        phase += rate / RATE
        if phase >= 1:
            phase -= 1
            rate, depth = rng.uniform(42, 85), rng.uniform(0.5, 0.95)
    breath = [e * rng.uniform(-1, 1) for e in follow(x, 0.003, 0.040)]
    breath = eq(eq(breath, "highpass", 1200), "lowpass", 5000)
    y = mix((drive(rough, 4.0), 0), (breath, -8))
    return eq(eq(y, "highpass", 220), "peak", 1500, 0.8, 7)


def wisp(x):
    first, second = shift(x, 7, 0.030), shift(x, 12.35, 0.024)
    turn = 2 * math.pi * 310 / RATE
    metal = [v * math.sin(turn * n) for n, v in enumerate(first)]
    y = eq(mix((first, 0), (second, -5), (metal, -5)), "highpass", 450)
    return eq(y, "highshelf", 3500, gain_db=6)


def heavy(x):
    under = eq(shift(x, -12, 0.040), "lowpass", 260)
    y = drive(mix((eq(x, "lowpass", 3500), 0), (under, 1)), 1.6)
    return eq(y, "lowshelf", 140, gain_db=5)


def brittle(x):
    fast, slow = follow(x, 0.0005, 0.015), follow(x, 0.012, 0.060)
    small = (peak(x) or 1.0) * 1e-3
    snap = [v * min(3.0, max(0.5, (f + small) / (s + small)))
            for v, f, s in zip(x, fast, slow)]
    shards = eq(shift(snap, 9, 0.012), "highpass", 2000)
    y = eq(mix((snap, 0), (shards, -3)), "highpass", 600)
    return eq(eq(y, "peak", 4200, 1.0, 6), "highshelf", 7000, gain_db=4)


def hollow(x):
    # Uneven spacing avoids a musical chord; the ring times fall with frequency.
    modes = []
    for hz, ring_s, gain in ((235, 0.16, 0), (520, 0.11, -2), (1130, 0.06, -6)):
        modes.append((eq(x, "bandpass", hz, math.pi * hz * ring_s / 2.2), gain))
    y = mix((eq(x, "lowpass", 2500), -4), *modes)
    return eq(eq(y, "highpass", 130), "highshelf", 3000, gain_db=-8)


RECIPES = {"creature": (brute, rasp, wisp), "object": (heavy, brittle, hollow), "analyze": ()}


# --- levels

def loudness(x):
    """RMS after the BS.1770 weighting filters. No gating, so it suits short clips."""
    x = biquad(x, (1.53512485958697, -2.69169618940638, 1.19839281085285,
                   -1.69065929318241, 0.73248077421585))
    return rms(biquad(x, (1.0, -2.0, 1.0, -1.99004745483398, 0.99007225036621)))


def fade_edges(x):
    x = list(x)
    for seconds, order in ((FADE_IN, 1), (FADE_OUT, -1)):
        count = int(seconds * RATE)
        for n in range(count):
            x[n if order == 1 else -1 - n] *= 0.5 - 0.5 * math.cos(math.pi * n / count)
    return x


def soft_limit(x):
    room = CEILING - KNEE
    return [v if -KNEE <= v <= KNEE else
            math.copysign(KNEE + room * math.tanh((abs(v) - KNEE) / room), v) for v in x]


def match_loudness(x, target):
    """Return x at the target loudness with its peaks held under the ceiling."""
    gain = target / (loudness(x) or 1.0)
    for _ in range(6):
        y = soft_limit([v * gain for v in x])
        error = target / (loudness(y) or target)
        if abs(db(error)) < 0.2:
            break
        gain *= min(error, 2.0)
    return y, db(gain)


# --- measurements

def fft(x):
    if len(x) == 1:
        return x
    even, odd = fft(x[::2]), fft(x[1::2])
    turned = [o * t for o, t in zip(odd, TWIDDLES[len(x)])]
    return [e + o for e, o in zip(even, turned)] + [e - o for e, o in zip(even, turned)]


TWIDDLES = {2 ** p: [cmath.exp(-2j * math.pi * k / 2 ** p) for k in range(2 ** p // 2)]
            for p in range(1, int(math.log2(FFT_SIZE)) + 1)}
HANN = [0.5 - 0.5 * math.cos(2 * math.pi * n / FFT_SIZE) for n in range(FFT_SIZE)]


def spectrum(x):
    """Summed power per bin. Each transform carries two real frames."""
    half = FFT_SIZE // 2
    padded = [0.0] * half + list(x) + [0.0] * FFT_SIZE
    starts = list(range(0, len(x) + half, half))
    power = [0.0] * half
    for a, b in itertools.zip_longest(starts[::2], starts[1::2]):
        one = padded[a:a + FFT_SIZE]
        two = padded[b:b + FFT_SIZE] if b is not None else [0.0] * FFT_SIZE
        bins = fft([complex(p * w, q * w) for p, q, w in zip(one, two, HANN)])
        for k in range(1, half):
            power[k] += abs(bins[k]) ** 2 + abs(bins[-k]) ** 2
    return power


def measure(x):
    level = peak(x)
    power = spectrum(x)
    width = RATE / FFT_SIZE
    in_band = [sum(p for k, p in enumerate(power) if lo <= k * width < hi) for _, lo, hi in BANDS]
    whole = sum(in_band) or 1.0
    edges = [len(x) * n // TIME_SLICES for n in range(TIME_SLICES + 1)]
    energy = [sum(v * v for v in x[a:b]) for a, b in zip(edges, edges[1:])]
    total = sum(energy) or 1.0
    loud = [n for n, v in enumerate(x) if abs(v) >= level * 0.1]
    return {
        "duration_s": round(len(x) / RATE, 4),
        "peak_dbfs": round(db(level), 2),
        "rms_dbfs": round(db(rms(x)), 2),
        "weighted_loudness_db": round(db(loudness(x)), 2),
        "first_sound_ms": round(loud[0] * 1000 / RATE, 1),
        "peak_at_ms": round(max(range(len(x)), key=lambda n: abs(x[n])) * 1000 / RATE, 1),
        "last_sound_ms": round(loud[-1] * 1000 / RATE, 1),
        "energy_by_time_percent": [round(100 * e / total, 1) for e in energy],
        "energy_by_band_percent": {name: round(100 * p / whole, 1)
                                   for (name, _, _), p in zip(BANDS, in_band)},
        "spectral_centre_hz": round(sum(k * width * p for k, p in enumerate(power))
                                    / (sum(power) or 1.0)),
    }


def clipped_samples(channels):
    """Count samples in runs of three or more at full scale."""
    count = 0
    for channel in channels:
        for full, run in itertools.groupby(channel, lambda v: abs(v) >= 0.999):
            if full:
                size = sum(1 for _ in run)
                count += size if size >= 3 else 0
    return count


def contrast_db(x):
    """Loudest 20 ms frame against a quiet one (the tenth percentile)."""
    size = RATE // 50
    frames = sorted(db(rms(x[n:n + size])) for n in range(0, len(x) - size + 1, size))
    return frames[-1] - frames[len(frames) // 10]


def differences(files):
    """How far apart each pair of variants is in band balance and spectral centre."""
    result = []
    for (a, one), (b, two) in itertools.combinations(files.items(), 2):
        bands = zip(one["energy_by_band_percent"].values(), two["energy_by_band_percent"].values())
        centres = one["spectral_centre_hz"], two["spectral_centre_hz"]
        result.append({
            "pair": [a, b],
            "energy_in_different_bands_percent": round(sum(abs(p - q) for p, q in bands) / 2, 1),
            "spectral_centre_ratio": round(max(centres) / max(1, min(centres)), 2),
        })
    return result


# --- files

def run(command, what):
    try:
        done = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, timeout=300)
    except subprocess.TimeoutExpired:
        raise FoleyError(what + " took more than five minutes and was stopped")
    if done.returncode:
        lines = done.stderr.decode("utf-8", "replace").strip().splitlines()
        raise FoleyError(what + " failed: " + (lines[-1] if lines else "no details given"))
    return done.stdout


def digest(path):
    value = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            value.update(block)
    return value.hexdigest()


def local(path):
    # Only the file protocol, so a playlist posing as audio cannot reach a network.
    return ["-protocol_whitelist", "file", "-i", "file:" + str(path)]


def probe(path):
    raw = run(["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries",
               "stream=codec_name,sample_rate,channels:format=duration", "-of", "json"]
              + local(path), "Reading the input as audio")
    info = json.loads(raw)
    if not info.get("streams"):
        raise FoleyError("the input has no audio track")
    stream = info["streams"][0]
    rate, channels = int(stream.get("sample_rate", 0)), int(stream.get("channels", 0))
    if rate < 1 or not 1 <= channels <= 8:
        raise FoleyError("the input must have 1 to 8 channels and a known sample rate")
    try:
        seconds = float(info.get("format", {}).get("duration", 0))
    except ValueError:
        seconds = 0.0
    check_length(seconds or None)
    return {"codec": stream.get("codec_name"), "sample_rate": rate, "channels": channels}


def check_length(seconds):
    """Containers may omit or misstate the length, so this also runs after decoding."""
    if seconds is None:
        return
    if seconds < MIN_SECONDS:
        raise FoleyError("the input lasts %.3f s; the minimum is %.2f s" % (seconds, MIN_SECONDS))
    if seconds > MAX_SECONDS + 0.001:
        raise FoleyError("the input lasts more than %.0f s; cut out one take first" % MAX_SECONDS)


def decode(path, rate, channels):
    raw = run(["ffmpeg", "-nostdin", "-v", "error"] + local(path)
              + ["-map", "0:a:0", "-t", str(MAX_SECONDS + 1), "-ac", str(channels),
                 "-ar", str(rate), "-f", "f32le", "pipe:1"], "Decoding the input")
    samples = array("f")
    samples.frombytes(raw[:len(raw) - len(raw) % 4])
    if sys.byteorder == "big":
        samples.byteswap()
    if not all(map(math.isfinite, samples)):
        raise FoleyError("the input contains samples that are not valid numbers")
    return samples


def save(path, x):
    pcm = array("h", (max(-32767, min(32767, round(v * 32767))) for v in x))
    if sys.byteorder == "big":
        pcm.byteswap()
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(RATE)
        out.writeframes(pcm.tobytes())


def load(path):
    with wave.open(str(path), "rb") as source:
        pcm = array("h")
        pcm.frombytes(source.readframes(source.getnframes()))
    if sys.byteorder == "big":
        pcm.byteswap()
    return [v / 32768 for v in pcm]


def draw(folder, names):
    command = ["ffmpeg", "-nostdin", "-v", "error", "-n"]
    for name in names:
        command += local(folder / name)
    rows = "".join("[%d:a]showspectrumpic=s=1000x240:legend=1:scale=log[r%d];" % (n, n)
                   for n in range(len(names)))
    joined = "".join("[r%d]" % n for n in range(len(names)))
    last = "vstack=inputs=%d" % len(names) if len(names) > 1 else "null"
    run(command + ["-filter_complex", rows + joined + last + "[out]", "-map", "[out]",
                   "-frames:v", "1", "file:" + str(folder / "spectrogram.png")],
        "Drawing the spectrogram")


# --- the job

def make_reference(mono):
    average = sum(mono) / len(mono)
    x = fade_edges(eq([v - average for v in mono], "highpass", 25))
    gain = min(REFERENCE_PEAK / (peak(x) or 1.0), MAX_REFERENCE_GAIN)
    return [v * gain for v in x], db(gain)


def process(source, folder, style):
    before = digest(source)
    info = probe(source)
    samples = decode(source, info["sample_rate"], info["channels"])
    check_length(len(samples) / info["channels"] / info["sample_rate"])
    level, average = peak(samples), rms(samples)
    if db(level) < -80:
        raise FoleyError("the input is silent (peak below -80 dBFS); record it again")
    clipped = clipped_samples(samples[c::info["channels"]] for c in range(info["channels"]))
    mono = decode(source, RATE, 1)
    warnings = []
    if clipped:
        warnings.append("clipping: %d source samples sit in full-scale runs; lower the input "
                        "gain and record again" % clipped)
    if db(level) < -30 or db(average) < -55:
        warnings.append("weak source: peak %.1f dBFS, RMS %.1f dBFS; raising it also raises "
                        "its noise" % (db(level), db(average)))
    if db(rms(mono)) < db(average) - 9:
        warnings.append("phase: most of the level is lost when the channels are joined to mono")
    if peak(mono) < 1e-5:
        raise FoleyError("the channels cancel out in mono; supply a single channel")
    reference, gain = make_reference(mono)
    if contrast_db(reference) < 12:
        warnings.append("low contrast: the quiet parts are within 12 dB of the loudest; this is "
                        "a steady sound or a noisy recording")

    folder.mkdir()  # fails if anything has appeared there since the first check
    try:
        save(folder / "reference.wav", reference)
        target = loudness(reference)
        names, gains = ["reference.wav"], {}
        for number, recipe in enumerate(RECIPES[style], 1):
            name = "%s_%02d_%s.wav" % (style, number, recipe.__name__)
            wet = fade_edges(recipe(reference))
            scale = rms(reference) / (rms(wet) or 1.0)
            out, extra = match_loudness([v * scale for v in wet], target)
            save(folder / name, out)
            names.append(name)
            gains[name] = db(scale) + extra
        files = {name: measure(load(folder / name)) for name in names}
        base = files["reference.wav"]
        if base["first_sound_ms"] > 50:
            warnings.append("late start: %.0f ms pass before the sound begins; cut the recording "
                            "closer and run again" % base["first_sound_ms"])
        variants = {name: files[name] for name in names[1:]}
        for name, found in variants.items():
            offset = found["weighted_loudness_db"] - base["weighted_loudness_db"]
            if abs(offset) > 1.5:
                warnings.append("%s: loudness is %+.1f dB from the reference" % (name, offset))
            if gains[name] > 24:
                warnings.append("%s: needed %.0f dB of make-up gain, so the source has little "
                                "energy where this recipe works" % (name, gains[name]))
        compared = differences(variants)
        for item in compared:
            if (item["energy_in_different_bands_percent"] < 10
                    and item["spectral_centre_ratio"] < 1.15):
                warnings.append("similar variants: %s and %s" % tuple(item["pair"]))
        draw(folder, names)
        after = digest(source)
        if after != before:
            raise FoleyError("the input changed while it was being processed; run again")
        report = {
            "style": style,
            "source": dict(info, name=source.name, sha256=before,
                           duration_s=round(len(mono) / RATE, 4), peak_dbfs=round(db(level), 2),
                           rms_dbfs=round(db(average), 2), clipped_samples=clipped),
            "reference_gain_db": round(gain, 2),
            "bands_hz": {name: [lo, hi] for name, lo, hi in BANDS},
            "files": files,
            "variant_differences": compared,
            "spectrogram_rows": names,
            "warnings": warnings,
        }
        (folder / "report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)  # only ever the folder created above
        raise
    return names, warnings


def main():
    parser = argparse.ArgumentParser(description="Make game-ready one-shots from one recording.")
    parser.add_argument("input", type=Path, help="local audio file, 0.08 to 30 seconds")
    parser.add_argument("output", type=Path, help="folder to create; it must not exist")
    parser.add_argument("--style", required=True, choices=sorted(RECIPES))
    args = parser.parse_args()
    try:
        for tool in ("ffmpeg", "ffprobe"):
            if not shutil.which(tool):
                raise FoleyError(tool + " was not found; install ffmpeg, which provides it")
        if not args.input.is_file():
            raise FoleyError("the input is not a file: %s" % args.input)
        if args.output.exists() or args.output.is_symlink():
            raise FoleyError("the output folder already exists: %s" % args.output)
        if not args.output.parent.is_dir():
            raise FoleyError("the output's parent folder does not exist: %s" % args.output.parent)
        names, warnings = process(args.input.resolve(), args.output.resolve(), args.style)
    except (FoleyError, OSError) as problem:
        print("foley: %s" % problem, file=sys.stderr)
        return 1
    for name in names + ["report.json", "spectrogram.png"]:
        print(args.output / name)
    for warning in warnings:
        print("warning: " + warning)
    return 0


if __name__ == "__main__":
    sys.exit(main())
