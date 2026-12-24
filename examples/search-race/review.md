# Search race · Decision record

**Decision** — Which responses may replace visible search results?

**Baseline** — Accept the last response to finish. The model starts every
request before completing any of them. Each response carries an ID so the
test can distinguish two searches with the same text.

**Acceptance rule** — Once the latest request returns, its rows must stay
visible through every subsequent completion. Protect the ordinary order too.

## Competing predictions

These are engineering hypotheses for the example. No external reviewer is
required to run it.

| Hypothesis | Prediction | Counterexample |
| --- | --- | --- |
| Comparing text is sufficient | Both instances of the same query can be treated as interchangeable | The earlier request returns a different snapshot after the newer one |
| Comparing request identity is sufficient in this model | A late response cannot replace a newer result | A completion that changes the displayed ID after the latest request returns |

## Reproduce

Run `python examples/search-race/replay.py` from the repository root. The
script enumerates permutations of the response order. It checks every
visible state from the latest request's completion onward, including
transient overwrites.

| Finish order | Query | Row | Text guard displays | ID guard displays |
| --- | --- | --- | --- | --- |
| 3 | ca | canoe | canoe | canoe |
| 2 | cat | catfish | canoe | canoe |
| 1 | ca | car | car | canoe |

**Decision** — Use request identity in this model. Matching text failed
three of the six repeated-query permutations. Request identity passed all
eight permutations across both inputs.

**Next unknown** — What if a canceled request can still submit a callback
after the view has been destroyed and rebuilt? Reproduce that lifecycle
with a fake service in the actual UI before choosing an implementation.
