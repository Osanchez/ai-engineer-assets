---
name: reframe
description: "Turn an informal request or symptom into a precise problem statement. Use when a user asks what something is called, wants a clearer brief, or needs to distinguish several plausible explanations before choosing a fix. Do not use when the problem is already precisely stated, or when the goal is clear and only the method or the test for success is missing."
metadata:
  skillport:
    repos:
      - all
    category: orchestration
    tags:
      - problem-framing
      - vocabulary
      - prompting
    lastReviewed: "2026-12-24"
  credits: "Lauren Tan, pstack (MIT), https://github.com/cursor/plugins/tree/main/pstack/skills/reframe"
---

# Reframe

Give the user language that changes what they can ask for. Keep their voice,
constraints and intended outcome. A useful term should suggest a decision or
an observation that could change the plan.

## Start with the evidence

1. Quote the shortest phrase that captures the goal. Inspect the original
   example, artifact or observation when available. Check summaries against it.
2. Separate what happened from what someone thinks caused it. If the evidence
   fits multiple explanations, name two or three and give one observable
   difference between them. Say which fits best and why, or leave the cause open.
3. Choose the term with the largest effect on the work. Explain it in one
   ordinary sentence using the user's example. Show what instruction that
   term makes possible.
4. Name the most consequential missing detail and what would change if the
   assumption were wrong. Inspect available evidence before asking the user.

## Match the depth to the request

For a clear task, give the phrase, term, meaning, blind spot and rewritten
request in a few lines. Omit terminology that leaves the next action unchanged.

For a vocabulary lesson or an open design question, rank the useful terms by
their impact on the design. For each, connect the user's wording to a plain
definition, a concrete instruction and a verified example where available.
Look at neighboring fields for a transferable method and state where each
analogy breaks. Open any source you cite and check that it uses the term in
the same sense. Omit unverified references.

Finish with one reusable prompt in the user's voice. Keep uncertain diagnoses
conditional. If the user also wants a verification plan, fold it into the
same prompt. Stop there for a prompt-only request. Otherwise continue with
the work the user requested.

## Constraints

- Never present a likely cause as established. Leave it open when the evidence
  fits more than one explanation.
- Never cite a source you have not opened.
- Keep the user's voice, constraints and intended outcome in the rewrite.

## Output

- The working term and its meaning, what would distinguish it from the other
  explanations, the blind spot and one rewritten request.
- For a vocabulary lesson or design question, the ranked terms come first.

## Example

> I type “ca”, then “cat”, and the results jump back to “ca”.

**Working term** — Out-of-order responses. The first search may finish last
and overwrite the results for the newer search.

**What would distinguish it** — Compare the query sent, completion order
and displayed rows. If both requests went out correctly and the rows revert
when “ca” finishes, investigate how results reach the screen. If the “cat”
response itself contains the “ca” rows, inspect how the service or cache
matches a query to its results.

**Blind spot** — A screen recording shows the jump but cannot tell us which
response supplied those rows.

**Rewritten request**

> Keep the results matched to my latest search. Trace what happens when I
> type “ca” and then “cat”. Find where the older rows enter the display,
> fix that step and show that the results stay on “cat” even when “ca”
> finishes last.

---

Adapted from [Lauren Tan’s pstack](https://github.com/cursor/plugins/tree/main/pstack/skills/reframe). The [MIT notice](LICENSE) travels with this folder.
