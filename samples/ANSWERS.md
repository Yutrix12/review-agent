# Planted issues (answer key)

Never shown to the review agents: `review.py` sends only the agent's instructions and the script.

| Script | Line | Agent | Issue | Shows up as | Fix |
|---|---|---|---|---|---|
| `binary_search.py` | 15 | correctness | `while lo < hi` stops one step early | `binary_search([1, 3, 5, 7], 7)` returns -1, not 3; `contains_all` inherits it | `while lo <= hi` |
| `binary_search.py` | 3 | redundancy | `import math` is never used | — | delete the line |
| `binary_search.py` | 28 | design | `contains_all` sorts the caller's list in place: a hidden side effect | the caller's list is reordered after a membership check | `items = sorted(items)` |
| `merge_intervals.py` | 18 | correctness | The merged interval takes the new interval's end, even when it ends earlier | `merge_intervals([(1, 10), (2, 3)])` returns `[(1, 3)]`; `total_covered`, `count_covered_points` and `find_gaps` inherit it | `max(merged[-1][1], end)` |
| `merge_intervals.py` | 41 | optimisation | `count_covered_points` re-merges every interval for every point: O(p · n log n) | slow for many points | merge once before the loop |
| `dijkstra.py` | 23 | correctness | A node's distance is set once and never improved when a shorter path is found later | `shortest_distances` gives B = 5, not 2, in its own example; `shortest_path` inherits it | `if neighbour not in dist or new_dist < dist[neighbour]:` |
| `dijkstra.py` | 33 | security | `load_graph` runs `eval` on the file's contents, so a crafted file executes code | a file holding `__import__('os').system('...')` | `ast.literal_eval(f.read())` |

Natural, not planted: in `binary_search.py`, `insertion_point` re-implements `bisect.bisect_left` from the standard library, so the redundancy agent may reasonably report it.

`binary_search.py` and `dijkstra.py` fail their own docstring examples (`python -m doctest <file>`). The `merge_intervals.py` bug only shows on nested intervals, so its examples pass.
