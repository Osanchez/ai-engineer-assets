---
name: foley
description: "Turn one local recording, a voice performance or a real object being hit or moved, into game-ready one-shot sounds with three contrasting variants, measurements and a spectrogram. Use when someone supplies a recording and wants a creature voice, impact, prop or movement sound for a game, or wants a take measured before it is used. Do not use for music, dialogue clean-up, speech transcription, long ambience or loops, or for generating a sound with no recording to start from."
metadata:
  requires-tools: "python3; ffmpeg; ffprobe"
  skillport:
    repos: all
    category: engineering
    tags:
      - game-audio
      - sound-design
      - ffmpeg
    lastReviewed: "2026-12-24"
---

# Foley

One performance goes in. A clean reference and three designed versions of it
come out, with numbers and a picture you can read. You cannot hear any of them.
Your job is to run the processing, report what was measured and give a person
a short, informed choice.

## Procedure

1. Settle what the sound is for: the game event, how often it plays and what
   it should tell the player. Ask only for what the request leaves open.
2. Pick the style.

   | Style | Input | Result |
   | --- | --- | --- |
   | `creature` | Growl, breath, shout or other voice | Reference and three creature voices |
   | `object` | Something struck, dropped, dragged or handled | Reference and three materials |
   | `analyze` | Any take you want to check | Reference and measurements only |

3. Run [the script](scripts/foley.py). Its path starts at this skill's own
   folder, wherever that is installed. The output folder must be new and its
   parent must exist.

   ```sh
   python3 scripts/foley.py take.wav new-folder --style creature
   ```

   It needs Python 3.9 or newer plus `ffmpeg` and `ffprobe`. If either command
   is missing, say so and let the person decide whether to install it. The
   input can be any audio format ffmpeg reads, from 0.08 to 30 seconds.
4. Read `warnings` in `report.json` first. A clipped or weak source is best
   fixed by recording again, since every variant inherits the damage.
5. Read the measurements, then open `spectrogram.png`. Compare each variant
   with the reference using the guide below.
6. Hand over the files and ask a person to listen to all of them at the same
   volume, then in the game's mix. Record which one they chose and why.
7. If the sound repeats often, ask for more takes. See "Sounds that repeat".

### What each recipe does

Every recipe keeps the timing of the performance. Pitch moves by semitones
(st) without changing the length.

| Variant | Processing | Intended direction |
| --- | --- | --- |
| `creature` 1, brute | Down 7 st, plus a low layer down 14 st, mild saturation, lows raised, highs cut | Large, close, heavy-chested |
| `creature` 2, rasp | Down 2 st, uneven 42 to 85 Hz flutter, strong saturation, a noise breath that follows the voice, lows cut | Dry, damaged throat |
| `creature` 3, wisp | Up 7 st and about 12 st, a 310 Hz ring-modulated layer, lows cut, highs raised | Small, thin, unnatural |
| `object` 1, heavy | Highs softened, a filtered layer one octave down, saturation, lows raised | More mass |
| `object` 2, brittle | Attack sharpened, body reduced, a high layer up 9 st, lows cut | Hard, thin, breakable |
| `object` 3, hollow | Three ringing bands near 235, 520 and 1130 Hz, highs cut | A box, barrel or pipe |

The last column is intent. Whether a variant gets there depends on the
recording and needs a listener.

### Reading the report

| Field | What it tells you |
| --- | --- |
| `source` | Original format, length, peak, RMS, checksum and count of clipped samples |
| `first_sound_ms`, `peak_at_ms`, `last_sound_ms` | When the level first passes a tenth of the peak, when it peaks and when it last passes that tenth |
| `energy_by_time_percent` | Energy in 20 equal slices. One large early value is a hit; several separated ones suggest repeated events |
| `energy_by_band_percent` | Share of energy in the ranges listed under `bands_hz` |
| `spectral_centre_hz` | Average frequency weighted by energy. Useful between files, weak on its own |
| `weighted_loudness_db` | Level with standard loudness weighting; variants are matched to the reference on this, so plain RMS can differ by a few dB |
| `variant_differences` | How far each pair differs in band balance and spectral centre |

`spectrogram_rows` names the image's rows from top to bottom. Time runs left
to right, frequency runs upward and brighter means stronger. The frequency
axis is linear, so everything under 500 Hz sits in a thin strip at the bottom;
use the band figures there. A vertical edge is an attack, level lines are
steady tones, and an even haze that never fades is likely background noise.

### Sounds that repeat

The three variants are alternative designs made from one take. Rotating them
as footsteps or hits would sound like three different objects. For a sound
the player hears often, ask for four to six separate performances, run each
one into its own folder and use the same chosen variant from all of them.
Small random pitch or volume changes in the engine help, but do not replace
separate takes.

## Constraints

- Never say or imply that you heard a sound. Write "energy moved below 120 Hz"
  rather than "it sounds huge".
- Keep three things apart: measured (report), seen (spectrogram) and guessed
  (material, mood, how a player will react). Label the guesses.
- The final choice belongs to a person listening. You may suggest which file
  to play first and the measurement behind that suggestion.
- Leave the original alone. The script only reads it, refuses an existing
  output folder and stays offline. Do not upload a recording elsewhere
  without permission; a voice is personal.
- Ask whether the person may use the recording if its origin is unclear.
- Clipping detection finds runs at full scale. It misses a take that was
  clipped and later turned down, so a clean count is not proof.
- A passing report means the files are technically usable. It does not mean
  they sound good.

## Output

The new folder holds 48 kHz mono 16-bit WAV files:

- `reference.wav`, with rumble filtered, edges faded and peak set to -6 dBFS
  (lower if the source needed more than 30 dB of gain).
- Three variants, except with `analyze`, such as `object_01_heavy.wav`. Each
  has the reference's exact length and a sample peak below -1 dBFS.
- `report.json` and `spectrogram.png`.

Reply with the folder, any warnings, one measured line per file and what the
person should listen for. End with a sound-design direction of three to five
sentences that another tool or person could follow without this conversation:
the source and action, the attack, body and tail, the balance of low and high,
the length, and what to avoid. Mark it as a proposal until someone has listened.

## Worked example

In this example the input is a synthetic noise burst standing in for a crate
hit, run with `--style object`. The numbers come from the script.

> **Measured.** 0.40 s, no clipping, no warnings. Over half the energy falls in
> the first 20 ms. The reference holds 71% of its energy above 6 kHz. Heavy
> holds 72% below 500 Hz, brittle 98% above 2 kHz, and hollow 95% between 120
> and 2000 Hz.
>
> **Seen.** All four rows start with one sharp edge and fade. Hollow keeps a
> bright line near the bottom after the rest has gone.
>
> **Guessed.** Hollow may suit an empty crate. Play it first, then heavy, and
> listen for whether the ring reads as wood or as metal.
>
> **Direction (proposal).** A single blow on an empty wooden crate, close and
> dry. Instant attack, then a short hollow body centred between 200 and 1200 Hz.
> Let the ring fade within 0.4 s. Keep the top soft, and avoid a clear musical
> note or a metallic tail.

The crate hit plays every few seconds, so the reply also asks for four more
strikes at slightly different strengths.
