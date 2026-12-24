# AI Engineer Assets

**Reusable agent skills for turning an observation into a decision you can test.**

I build small workflows for the parts of engineering where a convincing answer
is easy to get and a wrong answer is hard to spot. Each skill installs on its
own. Some name another skill for the next step and say what to do without it.
The examples show how I combine them, what I measure and where the evidence ends.

[Browse skills](#skills) · [Run the experiment](#a-fix-that-passes-the-first-two-tests) · [Install one skill](#installation) · [Design notes](#design-notes)

## Skills

| Domain | Skill | Use it when | What you get |
| --- | --- | --- | --- |
| General | [Ask the Round Table](general/skills/ask-round-table/SKILL.md) | Reviewers disagree on a decision | Competing predictions, a test, and a record of what changed the decision |
| General | [Reframe](general/skills/reframe/SKILL.md) | A symptom has several plausible causes | The right terms and the observation that separates them |
| General | [Sharpen](general/skills/sharpen/SKILL.md) | A task sounds clear but success is hard to verify | A runnable brief with a failure case and a regression check |
| Game development | [Trace Input Lag](game-development/skills/trace-input-lag/SKILL.md) | A jump or dash feels late | A trace from input to simulation to the first matching frame |
| Game development | [Game Asset Router](game-development/skills/game-asset-router/SKILL.md) | A request for a game asset doesn't name a pipeline | One matching skill per deliverable, in order, with the paid or local choice recorded |
| Game development | [Game Asset Ref](game-development/skills/game-asset-ref/SKILL.md) | A 3D model, level layout or icon set needs a picture first | A clean picture, checked by measurement and by eye, for a person to approve |
| Game development | [Tripo Game Asset Ref](game-development/skills/tripo-game-asset-ref/SKILL.md) | An approved picture must become a model within a triangle limit | A low-poly model from one paid call, with its measurements |
| Game development | [AAA Game Asset Ref](game-development/skills/aaa-game-asset-ref/SKILL.md) | A close-up hero model justifies the cost | A high-detail model from four approved views, and renders to review |
| Game development | [Local Game Asset Ref](game-development/skills/local-game-asset-ref/SKILL.md) | A model should be generated on your own Apple Silicon Mac | A cleaned, textured model with no fee per model |
| Game development | [Game Asset Audio](game-development/skills/game-asset-audio/SKILL.md) | A game needs a new sound effect, voice line or music | A generated sound, held until a person approves it by ear |
| Game development | [Game Asset Rig](game-development/skills/game-asset-rig/SKILL.md) | A finished mesh needs joints, skin weights or motion | A rigged, animated asset tested in motion before import |
| Game development | [Foley](game-development/skills/foley/SKILL.md) | You have a recording and need a game sound | Three contrasting variants, measurements and a spectrogram |

Some skills need an account, a key or another program. Their `SKILL.md`
frontmatter lists this under `metadata`, so you can check before installing.

| Key | What it lists |
| --- | --- |
| `requires-env` | Environment variables, such as API keys. Names only, never values |
| `requires-services` | Outside services, with paid ones marked |
| `requires-mcp` | MCP servers the agent must be connected to |
| `requires-tools` | Commands that must be installed |
| `credits` | Whose work the skill adapts or builds on, with the license and a link |

Items marked `(optional)` add a feature or a fallback. A skill with none of the
`requires` keys has declared no needs. The skills that call paid services show
the balance and an estimate, then ask before spending, unless your project's own
rules already allow it.

## A fix that passes the first two tests

> I type **ca**, then **cat**, and the search results jump back.

**Reframe** identifies two different suspects. The service could return the
wrong rows, or the view could accept a stale response. Recording the query,
response ID and displayed rows distinguishes them.

**Sharpen** turns the complaint into a test. Issue both requests, then
complete them in either order. A guard comparing each response's query with
the current text passes both cases.

**Ask the Round Table** challenges the assumption that text identifies a
request. What happens if I type **ca → cat → ca**? The first and third requests
have identical text and can return different data.

Run the [replay](examples/search-race/replay.py) with Python 3.10 or newer.
It uses only the standard library, with no network, model calls or timers.

```sh
python examples/search-race/replay.py
```

| Rule for updating the view | Failures in 2 completion orders | Failures in 6 completion orders with repeated text |
| --- | ---: | ---: |
| Accept every response | 1 | 4 |
| Match current query text | 0 | 3 |
| Match latest request ID | 0 | 0 |

In the reverse completion order, the text guard displays response **3 → 3 → 1**.
The request ID guard keeps **3 → 3 → 3**. This small model covers requests that
are all pending together. It says nothing yet about cancellation, offline
caches or a real UI. The [review record](examples/search-race/review.md)
shows what to test next.

## Installation

Copy a single skill directory, including its supporting files, into the
target project's skills folder. Pick the destination for your agent.

| Agent | Example path in your project |
| --- | --- |
| [Codex](https://developers.openai.com/codex/skills/) | `.agents/skills/ask-round-table/SKILL.md` |
| [Claude Code](https://code.claude.com/docs/en/skills) | `.claude/skills/ask-round-table/SKILL.md` |
| [Cursor](https://cursor.com/docs/skills) | `.cursor/skills/ask-round-table/SKILL.md` |

For example, clone this repository alongside your project. From the project
root, these commands install Round Table for Codex if the destination is free.

```sh
mkdir -p .agents/skills
test ! -e .agents/skills/ask-round-table && cp -R ../ai-engineer-assets/general/skills/ask-round-table .agents/skills/
```

In PowerShell, use the equivalent from the project root.

```powershell
New-Item -ItemType Directory -Force .agents/skills | Out-Null
if (-not (Test-Path .agents/skills/ask-round-table)) {
    Copy-Item ../ai-engineer-assets/general/skills/ask-round-table .agents/skills/ -Recurse
}
```

Try this first.

> Use Ask the Round Table offline. I plan to discard stale search results by
> comparing query text. Find a counterexample and show me how to test it.

Round Table is a review protocol. It ships without provider integrations,
accounts or credentials. External review requires tools and permission in
the host environment. Offline use produces a solo assessment. Some game asset
skills do include scripts that call a provider with your own key. No skill
ships with a key.

## Design notes

- The unit of installation is `<domain>/skills/<name>/`. Each folder follows
  the [Agent Skills format](https://agentskills.io/specification) and carries
  its own example. Agent-specific display metadata is optional.
- Use [the review template](general/skills/ask-round-table/references/decision-record.md)
  to carry decisions across sessions while leaving raw transcripts private.
- Run `python -m unittest discover -s tests -v` from this repository to check
  the examples, package layout, frontmatter declarations, local links and the
  skills' own offline tests. Some audio tests need macOS and are skipped
  elsewhere. These checks cannot measure how well a particular model follows
  the instructions.
- Reframe and Sharpen adapt [Lauren Tan's pstack](https://github.com/cursor/plugins/tree/main/pstack/skills).
  Both folders retain the upstream MIT license.
- Local Game Asset Ref builds on [trellis2mlx](https://github.com/lyonsno/trellis2mlx)
  by Noah Lyons, [TRELLIS.2](https://github.com/microsoft/TRELLIS.2) by Microsoft,
  [DINOv3](https://github.com/facebookresearch/dinov3) by Meta AI and
  [PyMeshLab](https://github.com/cnr-isti-vclab/PyMeshLab) by the CNR-ISTI Visual
  Computing Lab, among others. You install them separately, under their own
  licenses. The skill's Credits section has the full list.
- The review protocol, the other game development skills and the replay example
  were developed separately from those projects.

## License

[MIT](LICENSE), except where a folder has its own license file. Reframe and
Sharpen keep the MIT notice of the work they adapt. Programs and model weights
that a skill asks you to install keep their own licenses.
