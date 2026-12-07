"""Build datasets/quixbugs/ground_truth.json and datasets/quixbugs/clean_programs/.

Where each bug is comes from the dataset: the one code hunk that differs between
python_programs/<name>.py (buggy) and correct_python_programs/<name>.py (official fix).
The category and one-line description of each bug were assigned by hand from that hunk
(the QuixBugs paper only publishes counts per defect class, not a per-program list).

Each clean program is the buggy file with only that hunk replaced by the official fix, so
a buggy case and its clean twin differ in one line and share the same spec docstring.

Run:  python scripts/build_quixbugs_labels.py
"""

from __future__ import annotations

import difflib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent / "datasets" / "quixbugs"

# program -> (category, description). Categories use review_eval.models.Category values.
LABELS: dict[str, tuple[str, str]] = {
    "bitcount": ("wrong_operator", "Uses `^=` instead of `&=`, so `n` never reaches 0 and the loop never terminates."),
    "breadth_first_search": ("missing_condition", "Loops `while True` instead of `while queue`, so an unreachable goal makes `popleft()` raise on an empty queue."),
    "bucketsort": ("wrong_variable", "Iterates over `arr` instead of `counts`, so the output is built from the input values rather than the bucket counts."),
    "depth_first_search": ("logic_error", "Never adds the node to `nodesvisited`, so cycles in the graph cause infinite recursion."),
    "detect_cycle": ("null_handling", "Checks `hare.successor` without first checking `hare is None`, so an even-length acyclic list raises AttributeError."),
    "find_first_in_sorted": ("wrong_operator", "Loop condition `lo <= hi` with `hi = len(arr)` can index past the end and loop forever when x is absent."),
    "find_in_sorted": ("off_by_one", "Recurses on `binsearch(mid, end)` instead of `mid + 1`, so the search can loop forever when x is absent."),
    "flatten": ("logic_error", "Yields `flatten(x)` (a generator object) for non-list items instead of yielding `x` itself."),
    "gcd": ("swapped_arguments", "Recursive call passes `(a % b, b)` instead of `(b, a % b)`, so it never reaches the base case for most inputs."),
    "get_factors": ("wrong_return_value", "Returns `[]` instead of `[n]` when no factor up to sqrt(n) is found, dropping the last prime factor."),
    "hanoi": ("wrong_variable", "Records the move as `(start, helper)` instead of `(start, end)`."),
    "is_valid_parenthesization": ("wrong_return_value", "Returns `True` at the end instead of `depth == 0`, so unbalanced strings like '((' are accepted."),
    "kheapsort": ("logic_error", "Iterates over all of `arr` instead of `arr[k:]`, pushing the first k elements twice and duplicating them in the output."),
    "knapsack": ("wrong_operator", "Uses `weight < j` instead of `weight <= j`, so an item that exactly fills the remaining capacity is never taken."),
    "kth": ("logic_error", "Recurses with `k` instead of `k - num_lessoreq` on the upper partition, so the index is wrong (can raise IndexError)."),
    "lcs_length": ("off_by_one", "Reads `dp[i - 1, j]` instead of `dp[i - 1, j - 1]`, so it measures the wrong diagonal and overcounts."),
    "levenshtein": ("off_by_one", "Adds 1 when the first characters match, where matching characters should cost 0."),
    "lis": ("logic_error", "Assigns `longest = length + 1` instead of `max(longest, length + 1)`, so `longest` can decrease."),
    "longest_common_subsequence": ("logic_error", "On a match recurses with `b` instead of `b[1:]`, so a character of b can be reused."),
    "max_sublist_sum": ("logic_error", "Never resets the running sum with `max(0, ...)`, so a negative prefix drags down later sublists."),
    "mergesort": ("wrong_operator", "Base case `len(arr) == 0` instead of `<= 1`, so a one-element list recurses forever."),
    "minimum_spanning_tree": ("logic_error", "Calls `group_by_node[node].update(...)`, mutating a set shared with the loop, instead of rebinding it."),
    "next_palindrome": ("off_by_one", "Builds `len(digit_list)` zeros instead of `len(digit_list) - 1`, so an all-9s input gets one digit too many."),
    "next_permutation": ("wrong_operator", "Compares `perm[j] < perm[i]` instead of `perm[i] < perm[j]`, so it picks the wrong element to swap."),
    "pascal": ("off_by_one", "Inner loop uses `range(0, r)` instead of `range(0, r + 1)`, so each row is missing its last element."),
    "possible_change": ("missing_condition", "Base case lacks `or not coins`, so recursing with an empty coin list raises on `coins[0]`/unpacking."),
    "powerset": ("wrong_return_value", "Returns only the subsets containing `first`, dropping `rest_subsets` from the result."),
    "quicksort": ("wrong_operator", "Uses `x > pivot` instead of `x >= pivot`, so elements equal to the pivot (duplicates) are dropped."),
    "reverse_linked_list": ("logic_error", "Never updates `prevnode = node`, so every node's successor is set to None and the result is one node."),
    "rpn_eval": ("swapped_arguments", "Calls `op(token, a, b)` instead of `op(token, b, a)`, so non-commutative operators (-, /) get reversed operands."),
    "shortest_path_length": ("wrong_variable", "Uses `get(unvisited_nodes, nextnode)` instead of `distance` when relaxing an edge, so path lengths are wrong."),
    "shortest_path_lengths": ("swapped_arguments", "Uses `length_by_path[j, k]` instead of `[k, j]`, so the Floyd-Warshall update reads the wrong edge."),
    "shortest_paths": ("wrong_variable", "Updates `weight_by_edge[u, v]` instead of `weight_by_node[v]`, so node distances are never relaxed."),
    "shunting_yard": ("logic_error", "Never pushes the operator onto `opstack`, so operators are lost from the output."),
    "sieve": ("logic_error", "Uses `any(...)` instead of `all(...)`, so composite numbers are added to the list of primes."),
    "sqrt": ("logic_error", "Compares `abs(x - approx)` instead of `abs(x - approx ** 2)`, so the loop never converges."),
    "subsequences": ("wrong_return_value", "Base case returns `[]` instead of `[[]]`, so every result is empty."),
    "to_base": ("swapped_arguments", "Appends the digit (`result + alphabet[i]`) instead of prepending it, so the digits come out reversed."),
    "topological_ordering": ("wrong_variable", "Checks `outgoing_nodes` instead of `incoming_nodes`, so nodes are ordered before their dependencies."),
    "wrap": ("logic_error", "Never appends the remaining `text` after the loop, so the last line of output is lost."),
}


def program_names() -> list[str]:
    return sorted(
        p.stem
        for p in (ROOT / "python_programs").glob("*.py")
        if p.stem != "node" and not p.stem.endswith("_test")
    )


def code_end(lines: list[str]) -> int:
    """Index of the trailing top-level spec docstring, or len(lines) if there is none."""
    for i, line in enumerate(lines):
        if line.strip() == '"""' and i > 0 and not line.startswith(" "):
            return i
    return len(lines)


def bug_hunk(buggy: list[str], fixed: list[str]) -> tuple[str, int, int, int, int]:
    a = [ln.rstrip() for ln in buggy[: code_end(buggy)]]
    b = [ln.rstrip() for ln in fixed[: code_end(fixed)]]
    ops = difflib.SequenceMatcher(a=a, b=b, autojunk=False).get_opcodes()
    real = []
    for tag, i1, i2, j1, j2 in ops:
        if tag == "equal":
            continue
        old = [x.split("#")[0].strip() for x in a[i1:i2]]
        new = [x.split("#")[0].strip() for x in b[j1:j2]]
        if [x for x in old if x] == [x for x in new if x]:
            continue  # comment-only or blank-line-only difference
        real.append((tag, i1, i2, j1, j2))
    if len(real) != 1:
        raise SystemExit(f"expected exactly one code hunk, found {len(real)}")
    return real[0]


def main() -> None:
    clean_dir = ROOT / "clean_programs"
    clean_dir.mkdir(exist_ok=True)
    entries = []
    names = program_names()
    if set(names) != set(LABELS):
        raise SystemExit(f"label table mismatch: {sorted(set(names) ^ set(LABELS))}")
    for name in names:
        buggy_text = (ROOT / "python_programs" / f"{name}.py").read_text(encoding="utf-8")
        fixed_text = (ROOT / "correct_python_programs" / f"{name}.py").read_text(encoding="utf-8")
        buggy, fixed = buggy_text.splitlines(), fixed_text.splitlines()
        tag, i1, i2, j1, j2 = bug_hunk(buggy, fixed)
        new_lines = [ln for ln in fixed[j1:j2] if ln.strip()]
        old_lines = buggy[i1:i2]
        # Drop trailing blank lines from the buggy side of the hunk (next_palindrome).
        while old_lines and not old_lines[-1].strip():
            old_lines.pop()
            i2 -= 1
        if tag == "insert":
            # The bug is a missing line: label the lines on either side of the gap.
            line_start, line_end = i1, i1 + 1
        else:
            line_start, line_end = i1 + 1, i2
        category, description = LABELS[name]
        entries.append(
            {
                "program": name,
                "file": f"python_programs/{name}.py",
                "line_start": line_start,
                "line_end": line_end,
                "category": category,
                "severity": "high",
                "description": description,
                "kind": "missing_line" if tag == "insert" else "changed_line",
                "buggy_code": "\n".join(old_lines),
                "fixed_code": "\n".join(new_lines),
            }
        )
        clean = buggy[:i1] + new_lines + buggy[i2:]
        (clean_dir / f"{name}.py").write_text("\n".join(clean) + "\n", encoding="utf-8")
    out = {
        "source": "https://github.com/jkoppel/QuixBugs @ 4257f44b0ff1181dedaedee6a447e133219fcebf",
        "note": "Locations derived from buggy vs correct programs; categories and descriptions assigned by hand.",
        "bugs": entries,
    }
    (ROOT / "ground_truth.json").write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {len(entries)} labels and {len(entries)} clean programs")


if __name__ == "__main__":
    main()
