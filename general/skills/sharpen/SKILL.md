---
name: sharpen
description: "Rewrite a task as an actionable prompt with primary inputs, a method and a test that can catch a wrong result. Use when the goal is clear but success is vague, competing approaches need comparison, or a user asks for a stronger prompt. Do not use when the problem itself is still unclear or has several plausible causes, or to change the outcome the user asked for."
metadata:
  skillport:
    repos:
      - all
    category: orchestration
    tags:
      - prompting
      - acceptance-criteria
      - verification
    lastReviewed: "2026-12-24"
  credits: "Lauren Tan, pstack (MIT), https://github.com/cursor/plugins/tree/main/pstack/skills/sharpen"
---

# Sharpen

Make the existing task easier to execute and harder to pass by accident.
Preserve the requested outcome, constraints and deliverable.

## Answer four questions

1. **What would an experienced practitioner check first?** Identify one
   easy-to-miss failure that matters to this user. Explain its consequence.
2. **What can we inspect directly?** Find the original input, example,
   measurement or failing case behind any summary. Identify missing evidence
   and distinguish a proposed test input from an actual observation.
3. **Which method will answer the question?** Name the smallest useful
   procedure, the tools available for it and what each step reveals. When
   alternatives are testable, compare them on the same inputs with the same
   criteria. Preserve a baseline for comparison.
4. **How could we tell the result was wrong?** Define the expected outcome
   independently of the proposed solution. Include a case that exposes the
   suspected failure and a case that protects behavior already working.
   Decide what passes before running the check.

## Return one prompt

Write a prompt another person could use without reading the conversation.
Include the outcome, relevant inputs, method, acceptance check and scope
limits. Use the user's words where they are already precise. If a prior
rewrite exists, improve it in place.

For a clear task, give the key insight and the prompt. For a detailed review,
show the four answers first. Leave genuine preference decisions to the user.
Avoid creating extra deliverables or inventing numerical targets.

If asked only for a prompt, stop after the rewrite. If execution is in scope,
run the checks, recommend an approach based on the results and report any
untested assumptions. A proposed experiment is still a proposal until run.

## Constraints

- Never change the requested outcome, constraints or deliverable.
- Never report a proposed test input or experiment as something observed.
- Set the pass criteria before running the check, and keep them independent of
  the proposed solution.

## Example

> Keep the results matched to my latest search.

A fast connection can hide an ordering bug. A controllable test double lets
the test choose which response finishes first without relying on delays.
Give each response distinct rows so the test can see which one was displayed.

**Sharpened prompt**

> Fix the search results jumping back to an earlier query. Use the existing
> search view with a fake search service. Start “ca” and then “cat” before
> completing either request. Have “ca” return only “car” and “cat” return
> only “catfish”. Exercise both completion orders below on the current
> implementation, then repeat after the smallest fix that addresses the
> observed cause. Keep the existing search timing and matching rules.
> Report what the view actually displayed in each run.
>
> | Complete first | Complete second | What must hold |
> | --- | --- | --- |
> | “cat” | “ca” | “catfish” appears after “cat” finishes and remains the only row after “ca” finishes. |
> | “ca” | “cat” | Once both finish, “catfish” is the only row. |

The second case protects the ordinary completion order. The first catches a
late overwrite even when the application sent both queries correctly.

---

Adapted from [Lauren Tan’s pstack](https://github.com/cursor/plugins/tree/main/pstack/skills/sharpen). The [MIT notice](LICENSE) travels with this folder.
