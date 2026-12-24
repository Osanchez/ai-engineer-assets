# AI Engineer Assets

**Reusable agent skills for turning an observation into a decision you can test.**

I build small workflows for the parts of engineering where a convincing answer
is easy to get and a wrong answer is hard to spot. Each skill stands alone.
The examples show how I combine them, what I measure and where the evidence ends.

[Browse skills](#skills) · [Run the experiment](#a-fix-that-passes-the-first-two-tests) · [Install one skill](#installation) · [Design notes](#design-notes)

## Skills

| Domain | Skill | Use it when | What you get |
| --- | --- | --- | --- |
| General | [Ask the Round Table](general/skills/ask-round-table/SKILL.md) | Reviewers disagree on a decision | Competing predictions, a test, and a record of what changed the decision |
| General | [Reframe](general/skills/reframe/SKILL.md) | A symptom has several plausible causes | The right terms and the observation that separates them |
| General | [Sharpen](general/skills/sharpen/SKILL.md) | A task sounds clear but success is hard to verify | A runnable brief with a failure case and a regression check |
| Game development | [Trace Input Lag](game-development/skills/trace-input-lag/SKILL.md) | A jump or dash feels late | A trace from input to simulation to the first matching frame |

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
the host environment. Offline use produces a solo assessment.

## Design notes

- The unit of installation is `<domain>/skills/<name>/`. Each folder follows
  the [Agent Skills format](https://agentskills.io/specification) and carries
  its own example. Agent-specific display metadata is optional.
- Use [the review template](general/skills/ask-round-table/references/decision-record.md)
  to carry decisions across sessions while leaving raw transcripts private.
- Run `python -m unittest discover -s tests -v` from this repository to check
  the examples, package layout and local links. These checks cannot measure
  how well a particular model follows the instructions.
- Reframe and Sharpen adapt [Lauren Tan's pstack](https://github.com/cursor/plugins/tree/main/pstack/skills).
  Both folders retain the upstream MIT license. The review protocol, game
  development skill and replay example were developed separately.
