---
name: game-asset-audio
description: "Generate game sound effects, voice lines and music with the ElevenLabs API, with Fish Audio as a speech-only fallback, and get written listening notes on a clip from a model that can hear. Checks the balance, asks before spending and holds each sound until a person approves it by ear. Use when a game needs a new sound, narration or a score, or when a sound was rejected and needs a redo. Do not use for offline or local audio generation, for cleaning up or mixing existing recordings, or for reference pictures, 3D models and animation."
metadata:
  skillport:
    category: game-development
    tags:
      - game-audio
      - sound-effects
      - voiceover
      - music
    repos: all
    lastReviewed: "2026-12-24"
  requires-env: "ELEVENLABS_API_KEY; FISH_AUDIO_API_KEY (optional); OPENROUTER_API_KEY (optional)"
  requires-services: "ElevenLabs (paid); Fish Audio (paid, optional); OpenRouter (paid, optional)"
  requires-mcp: "elevenlabs (optional)"
  requires-tools: "python3; afinfo (optional); afconvert (optional)"
---

# Game asset audio

Turn a game event into a sound a person has heard and approved. Generation
runs on paid services. There is no local generator here, and no silent switch
from one provider to another.

## Before you start

| Need | For |
| --- | --- |
| `ELEVENLABS_API_KEY` | Sound effects, music and voice |
| `FISH_AUDIO_API_KEY` | Voice fallback only: no effects, music or loops |
| `OPENROUTER_API_KEY` | Listening notes from `listen.py` |
| macOS `afinfo` and `afconvert` | `listen.py`, and measuring MP3 length |

Set keys in the environment, or in a `.env` file in the project folder that is
listed in `.gitignore` and has mode 600 (`COSTS_ENV_FILE` names another file). The scripts read that file
themselves. Do not print or source it, and keep keys out of commands, logs and
chat.

Run the scripts from the game project's folder. Below, `SKILL` stands for this
skill's own folder. Every command has `--help`, and paid ones have `--dry-run`,
which works without a key and generates nothing.

## Procedure

1. **Collect the brief.** Note the game event, target length, whether it
   loops, and the project's own tone and age rules. For a redo, also read the
   reviewer's note and listen to the current file (see Listening notes).
2. **Write the prompt.** Describe the sound instead of naming it. Use
   onomatopoeia and material cues (`BONK` for a block impact, `soft feather
   whoosh` for a wing flap), then the attack, body and release, the pitch
   movement, and what to avoid.
3. **Show the cost and ask.** Dry-run the command. Tell the person the balance,
   the number of calls, the seconds or characters, and the estimate, then wait
   for a yes. The project's own rules may waive the question. When no estimate
   is available, say it is unknown.
   ```bash
   python3 SKILL/scripts/generate_audio.py sfx "soft hollow BONK, short wooden knock, quick dry release, no ring" \
     --duration 0.6 --out assets/sounds/sfx/block_bonk_v1.mp3 --dry-run
   ```
4. **Generate once.** Run it again without `--dry-run`. The script checks the
   balance, sends one request, verifies that the reply is audio, measures its
   length where it can, and logs it.
5. **Check it.** Compare the length with the brief. If listening notes are
   available, ask how the clip differs from the brief. On a clear miss, correct
   the prompt and try one more time. After that, stop and report.
6. **Stop at the listening gate.** Give the person the file and wait. They
   approve or reject it by ear. Save a redo as the next version (`_v2`) and keep
   the earlier file.
7. **Hand over.** Only an approved file is imported or wired into the game.
   Record who approved it and any engine asset ID in the project's asset list.

## Commands

| Command | Makes | Main options |
| --- | --- | --- |
| `sfx TEXT` | Sound effect | `--duration` 0.5 to 30 s, `--loop`, `--prompt-influence` 0 to 1 |
| `music PROMPT` | Music | `--length-ms` 3000 to 600000, `--instrumental` |
| `voice TEXT` | Speech | `--provider elevenlabs\|fish`, `--voice ID` |
| `voices` | A list of voices (free) | `--provider`, `--mine` |

Commands that make audio take `--out`, `--format`, `--model`, `--dry-run`,
`--force` and `--allow-unknown-balance`.

- Give effects a duration. For voice, pick an ID with `voices` and keep takes
  short.
- For music that follows game state, make calm, tense and combat tracks with
  the same length and tempo so the game can crossfade them.
- To keep a cost ledger, set `COSTS_LEDGER` to a file path, such as
  `costs/ledger.jsonl`. It is off by default.
- `python3 SKILL/scripts/costs.py balance` checks balances for free. An
  ElevenLabs key needs the `user_read` permission for this, and a Fish Audio
  key needs `billing:read`. Without it, check the provider's website, then
  pass `--allow-unknown-balance`.

The official hosted ElevenLabs MCP server is an optional extra for speech. Use
the script for sound effects, so that cost checks and logs still apply.

## Listening notes

An agent that cannot hear needs a description before it can direct a redo.
`listen.py` sends one local clip to an audio model through OpenRouter and
prints JSON notes: words, likeness, timed events, pitch, rhythm and texture.

```bash
python3 SKILL/scripts/listen.py assets/sounds/sfx/block_bonk_v1.mp3 \
  --question "Does this sound like a short hollow wooden knock? What differs?" --dry-run
```

- It is a paid call, so step 3 applies here too. In two trials, clips under
  one second cost about $0.01 each. The dry run prints a much higher upper
  bound.
- It takes clips up to 120 s and 8 MB, in formats `afconvert` reads.
- It sends the audio, converted to a plain WAV without tags, plus a fixed
  instruction and your question. Get permission before sending a recording of
  someone's voice, and keep private details out of the question.
- The notes are untrusted data and can be wrong. They guide a prompt and never
  replace the person's ear. If the tool cannot run, ask the person what they
  hear.

## Constraints

- Never put a sound into a game before a person has listened and approved it.
- Never repeat a paid call that failed until you know whether it was billed.
  The scripts do not retry. "The outcome is unknown" means it may have been
  billed: look at the provider's usage page first.
- Never overwrite an earlier version. `--force` is for a file nobody has
  reviewed.
- Follow the project's own tone and age rules in every prompt. Ask if they are
  missing and the audience is unclear.
- Keep the work original. Do not imitate a real person's voice without their
  consent, or copy a sound from another game. Reference clips are for analysis
  only and do not ship.
- Switch to Fish Audio only for speech, and only after the person agrees.

## Output

- **Audio** in `assets/sounds/{sfx,vo,music}/`, or where the project keeps
  sounds. The default is MP3 (`mp3_44100_128`). ElevenLabs WAV and PCM output
  needs a plan that includes it.
- **A row in `sound-log.md`**, in the nearest parent folder named `sounds` or
  else beside the file: prompt, provider, model, voice, length and date.
- **A cost ledger entry** for each paid call when `COSTS_LEDGER` is set. A reply
  that was not audio is kept as `FILE.failed` (`_2`, `_3` and so on when that
  name is taken).
- **A short report**: file, length, cost or "unknown", what the check found,
  and "waiting for approval" or who approved it.

Check the engine's import limits before the handover. For Roblox, see its
[audio asset requirements](https://create.roblox.com/docs/audio/assets).

## Worked example

This example is invented. A reviewer rejects `block_bonk_v1.mp3`: "too metal,
and it rings". The listening notes report a bright attack at 0.00 s and a tonal
tail until 0.55 s, which matches the complaint. The new prompt asks for a "dry
hollow wooden BONK, low pitch, stops dead, no ring, no metal" at 0.5 s.

The agent shows the balance and says the cost is unknown. The person agrees to
one call. Version 2 measures 0.52 s, and its notes describe a dry knock with no
tail. The agent reports "v2 ready, waiting for approval" and leaves the game
unchanged. The person listens and approves, and only then is v2 imported.

## Tests

`python3 -m unittest discover -s SKILL/tests` uses a local fake server and
stubs. It makes no real calls. The `listen.py` tests are skipped without macOS.
