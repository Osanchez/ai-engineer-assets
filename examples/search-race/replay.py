"""Exhaustively replay small request races. No network, sleeps or model access."""

from itertools import permutations


def replay(queries, order, policy):
    """Issue every request, then complete them in the supplied order.

    The request index doubles as a unique marker in each response. Compare
    identities even when two requests used the same query text.
    """
    if not queries or sorted(order) != list(range(len(queries))):
        raise ValueError("Expected one completion per request")
    latest = len(queries) - 1
    checks = {
        "arrival": lambda i: True,
        "query": lambda i: queries[i] == queries[latest],
        "request": lambda i: i == latest,
    }
    visible = None
    trace = []
    for i in order:
        if checks[policy](i):
            visible = i
        trace.append(visible)
    return trace


def outstanding(queries, policy):
    """A stale response must never replace the latest completed search."""
    latest = len(queries) - 1
    failures = []
    for order in permutations(range(len(queries))):
        frames = replay(queries, order, policy)
        if any(frame != latest for frame in frames[order.index(latest):]):
            failures.append(order)
    return failures


def main():
    scenarios = [("ca", "cat"), ("ca", "cat", "ca")]
    for policy in ("arrival", "query", "request"):
        counts = [len(outstanding(seq, policy)) for seq in scenarios]
        print(f"{policy:8}  {counts[0]}/2 failures  {counts[1]}/6 failures")
    print("Counterexample with ca, cat, ca and completion order 3, 2, 1")
    for policy in ("query", "request"):
        frames = replay(scenarios[1], (2, 1, 0), policy)
        print(f"{policy:8}  visible response IDs {[x + 1 for x in frames]}")


if __name__ == "__main__":
    main()
