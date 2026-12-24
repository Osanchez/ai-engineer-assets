---
name: game-asset-ref
description: "Generate a clean 2D reference picture for image-to-3D (prop, vehicle, character, creature), a top-down level layout draft or a game UI icon through OpenRouter, then check it by measurement and by eye. Use when a 3D model needs a reference picture before any image-to-3D call, when a level needs a layout draft, or when a set of icons must share one style. Do not use for making the 3D mesh itself, finished textures, marketing art or photo editing."
metadata:
  skillport:
    repos:
      - all
    category: game-development
    tags:
      - image-generation
      - reference-art
      - image-to-3d
      - openrouter
    lastReviewed: "2026-12-24"
  requires-env: "OPENROUTER_API_KEY"
  requires-services: "OpenRouter (paid)"
  requires-tools: "python3"
---

# Game asset reference pictures

An image-to-3D tool copies the faults of the picture it gets. A glow becomes
geometry, a cropped wheel stays cropped, an arm touching the body fuses to it.
Fixing the picture costs far less than fixing or rebuying the mesh.

## Before you start

- Run commands from the project folder. `SKILL_DIR` below is this skill's folder.
- Python 3.9 or newer. The picture check also needs Pillow and NumPy; SciPy is
  optional. If they live in another Python, set `REF_CHECK_PYTHON` to its path.
- `OPENROUTER_API_KEY` comes from the environment or the project's `.env`
  (readable only by you: `chmod 600 .env`). Never put it in a command, file or
  chat.
- Ask for a **source photo or drawing** of the subject and keep it beside the
  results as `<slug>_source.<ext>`. For a map, a sketch or written layout does
  the same job. Generated icons need none. Without a source, stop and ask:
  there is nothing to judge the result against.

## Procedure

1. **Choose a preset.**

   | Call | Model | Size | Quality |
   | --- | --- | --- | --- |
   | `--type item --detail simple` | `black-forest-labs/flux.2-klein-4b` | 768x768 | - |
   | `--type item` (`--detail full`) | `black-forest-labs/flux.2-klein-4b` | 1024x1024 | - |
   | `--type item --detail hero` | `openai/gpt-image-2.6-sunburst` | 1024x1024 | high |
   | `--type character` | `openai/gpt-image-2.6-sunburst` | 768x1024 | high |
   | `--type map` (draft) | `openai/gpt-image-2.6-sunburst` | 1024x576 | medium |
   | `--type map --final` | `openai/gpt-image-2.6-sunburst` | 1536x864 | high |
   | `--type icon` (add `--style glyph` for a flat white pictogram) | `openai/gpt-image-2.6-sunburst` | 1024x1024 | high |

   Take `simple` or `full` for plain shapes such as rocks and crates, `hero` for
   creatures and props seen up close. `--size WxH` overrides the size: multiples
   of 16, ratio at most 3:1, and at most 1024 on the long edge except for maps.

2. **Write the prompt as the subject only.** The script adds the framing: white
   background, 10% margin, flat light, no shadow, glow or text. Characters also
   get an A-pose with no wings and no held items.

3. **Show the balance and the estimate, then ask.** Both commands are free:

   ```bash
   python3 "$SKILL_DIR/scripts/costs.py" balance --provider openrouter
   python3 "$SKILL_DIR/scripts/generate_ref.py" --type item --detail hero \
     --prompt "<subject>" --out assets/refs/<slug>_ref_v1.png --estimate <usd> --dry-run
   ```

   Take the estimate from the model's page on openrouter.ai. Without `--estimate`
   the script uses the median of past ledger entries for that model and size, or
   says "unknown"; then tell the person it is unknown. Wait for a clear yes
   before the paid call, unless the project's own rules already allow it.

4. **Generate** with the same command without `--dry-run`. The script refuses
   when the balance is unreadable, below the estimate or below $0.25, or when the
   output folder is not writable, and sends the request once. If it reports that
   the outcome is unknown, the call may have been billed.

5. **Read the measured check.** Items and characters are checked after saving:
   background, shadow, one object, margin and subject size.
   - Exit 2 is a failure; the picture is kept.
   - "check: SKIPPED" means nobody checked it. Never report it as passed.
   - A margin-only miss is repaired free into `<name>_padded.png`. Use that file.
   - Check any picture again with
     `python3 "$SKILL_DIR/scripts/check_ref.py" --image <png> --type item --fix-margin`
     (or `character`, `map`; `map` checks only the preset sizes).
   - Icons sit on flat magenta (glyphs on black) and are not checked. Remove the
     background, then look at the icon at its real size.

6. **Judge it against the source.** Open both pictures and compare them by eye.
   Pixel-difference scores are too brittle for this, so do not use them.
   - All: every requested feature is there, light is even, parts are separate,
     nothing glows, see-through parts are opaque or left out.
   - Item: silhouette, main volumes, panel breaks and proportions match.
   - Character: A-pose with gaps at arms and legs, correct limb count,
     head-to-body ratio, recognizable outfit.
   - Creature: limb count and arrangement, body plan, horns, tail and eyes.
   - Map: zones, paths and relative scale follow the sketch.

   Say **PASS**, or **RETRY** with the exact fault, such as "hood too long
   against the cabin". Put that fault into the next prompt word for word and
   save to a new filename.

7. **A person approves the picture.** Show the source and the result side by
   side. Stop until they approve. No image-to-3D call before that.

## Constraints

- At most 3 retries per picture (4 generations), counting every kind of failure
  together. Then stop and show the best picture, the remaining faults and the
  total spent, failed attempts included. Continue only if the person says so.
- Never repeat a paid call blindly. After an error or timeout, check the
  provider's activity page first; the first call may have been billed.
- Never record an approval on someone's behalf.
- Model names and prices change. Check that the model is still listed before a
  large batch.

## Cost ledger (optional)

Set `COSTS_LEDGER=<path>.jsonl` to a file you choose and each paid call adds one
line: what, model, cost, status and file. Without it nothing is written. Add
other work with `costs.py add` and read totals with `costs.py report`. Leave out
a cost you do not know. The ledger holds prompts, so keep it out of public repos.

## Output

- The approved PNG (the `_padded` one when the margin was repaired) and its source.
- The check result, the comparison verdict and the number of retries.
- The cost OpenRouter reported and who approved the picture.

## Worked example

This example is invented; the numbers show the flow, not real prices.

> "I need a rusty wheelbarrow model." The person supplies `wheelbarrow_source.jpg`.

The dry run shows a balance of $6.00 and an estimate of $0.20, and the person
says go. Version 1 passes the measured check, but beside the photo the two legs
have merged into one block: **RETRY**, "legs merged, must be two separate legs".
Version 2 has separate legs and fails only on a 4% margin, which the script pads
free. Verdict **PASS** on `wheelbarrow_ref_v2_padded.png`, one retry used, $0.40
spent. The person approves it, and only then does it go to image-to-3D.

## Related skills and credits

`tripo-game-asset-ref`, `aaa-game-asset-ref` and `local-game-asset-ref` turn the
approved picture into a model. If none is installed, hand over the approved PNG
and stop there.

Pictures come from FLUX.2 klein by [Black Forest Labs](https://bfl.ai) and GPT
Image by [OpenAI](https://openai.com), called through
[OpenRouter](https://openrouter.ai). The checker uses
[Pillow](https://python-pillow.org), [NumPy](https://numpy.org) and
[SciPy](https://scipy.org).
