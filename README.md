# Review agent (proof of concept)

Review agents that look at a single Python script and report each problem: where it is, why it's wrong, and a minimal fix. They run on Claude Code, the AI coding assistant.

## Run

```
python review.py samples/binary_search.py
python review.py samples/dijkstra.py --agent correctness
```

This needs Python 3.11+ and Claude Code, with no packages to install. If `claude` isn't on your PATH, set `CLAUDE_CODE_PATH`. The findings are printed and also saved to `results/<script>.<agent>.json`.

To review and fix in one go:

```
python fix.py samples/dijkstra.py
```

The agents run one after another, in this order: correctness, security, design, optimisation, redundancy. Each one reviews the code as the earlier agents left it, so no agent reviews a bug that has already been fixed.

Each fix is applied on its own and then checked by running the script's docstring examples in a separate process:
- A correctness or security fix stays only if every example that passed before still passes.
- Any other agent's fix must leave every example's result unchanged.
- A fix is rejected if it breaks the import, edits the examples themselves, or can't be found in the code.

The original script is never changed. The output goes to `results/`:
- `<script>.fixed.py`: the fixed script
- `<script>.fix.diff`: the diff from the original
- `<script>.fix_report.json`: every finding, with what happened to it and why

## Layout

| Path | What it is |
|---|---|
| `fix.py` | Runs the agents in order and applies their fixes, keeping only the fixes that pass the docstring examples. |
| `review.py` | Runs every agent in `agents/` on one script. Claude Code is called headless, with no tools and no project settings, so it sees only the agent's instructions and the script. |
| `agents/` | One instruction file per review agent: `correctness`, `redundancy`, `optimisation`, `design` and `security`. Each covers only its own kind of problem. |
| `samples/` | Three small algorithm scripts to develop on, with planted issues for the agents to find. |
| `samples/ANSWERS.md` | Where the planted issues are. It is never sent to the agents. |
| `local_llm/` | The earlier local-model (Ollama) version of the correctness agent. It's kept for later and isn't used. |

## Adding an agent

Create `agents/<name>.md` in the same format as `correctness.md`:
1. the instructions
2. a line containing `<<<USER>>>`
3. a template that uses `{{file}}` and `{{code}}`

`review.py` picks it up automatically.

## Status

Each sample has one planted correctness bug, plus one planted issue for each of the other agents; see `samples/ANSWERS.md`. Every planted issue is found by the agent responsible for it, each with a working fix.

`fix.py` on the three samples (about $0.25 per script) applied 10 fixes and rejected none:
- Every planted issue was fixed.
- All docstring examples pass afterwards.
- The fixed scripts agree with brute-force answers on 20,000 random inputs.

When the agents ran separately, the redundancy agent called the `visited` check in `dijkstra.py` dead code, but that was only true while the correctness bug was there. In `fix.py` the redundancy agent runs after that bug is fixed, so it no longer reports it.

Each fix is also checked without running it, for names that aren't defined anywhere. This was added after a real case: an `eval` → `ast.literal_eval` fix that left out `import ast` passed the examples, because no example calls that function.

Limits:
- The docstring examples are a weak check. They only cover the inputs someone wrote down. The `merge_intervals.py` bug isn't caught by any of its examples.
- A fix that's wrong on inputs nobody wrote an example for can still get through.
