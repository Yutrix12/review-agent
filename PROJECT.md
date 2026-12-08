# Review agent: project notes

This file is for whoever picks the project up on another machine. That includes a fresh Claude Code session, which won't have the notes kept on the original machine. It covers what the project is for, what has been decided and why, how to set it up, and where it stands. The README covers only how to run it.

## Goal

A developer runs the tool on their own code. It reviews a script or area and reports, for each problem:
- where it is;
- why it's a problem;
- a fix or optimisation.

The most important requirement is that a fix must not break anything connected to the code it changes, such as callers or other functions that depend on it. After the fixes go in, the tool reports what was fixed and what was rejected.

It is not a CI bot and it doesn't comment on pull requests. It's meant to be handed to clients as an MCP server, so it runs inside their own AI coding assistant (Claude Code, Cursor and so on). The assistant's model does the reasoning. Our code supplies:
- the agent instructions;
- the context the model gets;
- the checks on each fix.

It has to work on any product, not just our sample files.

## Current scope: a proof of concept on single scripts

On 2026-12-08 the project was restarted from scratch. The earlier version had grown into an evaluation framework that was too big to follow. It had the QuixBugs and SWE-rebench datasets, Docker task images, a scorer and a test suite. That code was deleted, but it's still in git history (commit `4e8e3d6`) if it's ever needed.

The proof of concept works only on single Python scripts. Development happens on the three sample scripts in `samples/`, and the plan is to improve from there.

Don't add datasets, benchmarks, Docker, test suites or evaluation frameworks unless that is decided explicitly.

## Why Claude Code and not a local model

The first version ran a local model (qwen3:8b through Ollama) on a laptop GPU with 8 GB of VRAM. Its reasoning was the bottleneck we measured: it missed bugs that a stronger model finds easily.

Clients will be using an AI coding assistant anyway, so the agents run on that assistant's model. For now that means Claude Code, called headless.

The old local-model code is in `local_llm/`. It's kept for later and nothing imports it.

## How it works

### `review.py`
Runs one or all agents on a script and prints the findings.
- Each agent is a Markdown file in `agents/`. It holds the instructions, a `<<<USER>>>` line, and a template with `{{file}}` and `{{code}}`.
- The script is sent with line numbers.
- Claude Code is called as `claude -p --output-format json --json-schema ... --tools "" --setting-sources ""`, from an empty temporary folder. That way the agent sees only its instructions and the script, with no files, tools or settings it could pick up by accident.
- The JSON schema forces every finding into the same shape:
  - the line range;
  - an explanation;
  - a category and a severity;
  - a confidence;
  - a suggested fix, given as `{original, replacement}`.

### The five agents
Each agent covers only its own kind of problem and is told to ignore the rest.
- **correctness:** wrong results for valid inputs. It must give a concrete input with the expected and actual output.
- **security:** code execution (`eval`, `pickle`, `shell=True`), injection, path traversal, secrets, and denial of service. It needs a realistic route for an attacker.
- **design:** hidden side effects, interfaces that are easy to misuse, coupling, and functions doing several jobs. It needs a concrete way a caller goes wrong.
- **optimisation:** complexity, repeated work inside loops, the wrong data structure, and throwaway copies. It must state the complexity before and after.
- **redundancy:** duplicated logic, re-implemented built-ins, dead code, and the same value computed twice.

Every agent must give a minimal fix that leaves behaviour unchanged for existing callers; for correctness and security, only the broken behaviour should change. A fix must also be complete on its own: if it uses a module, it includes the import.

### `fix.py`
Runs the agents in this order: correctness, security, design, optimisation, redundancy. Each one reviews the code as the earlier agents left it.

This order solved a real conflict. When the agents reviewed the original code separately, the redundancy agent called a check in `dijkstra.py` dead code. That was only true because of the correctness bug, and removing it would have stayed wrong once the bug was fixed.

Each fix is applied on its own and kept only if it passes these checks:
1. It compiles.
2. It doesn't use any name that isn't defined or imported anywhere. This is checked without running the code, using `symtable`, and only counts names the fix adds.
3. It passes the script's docstring examples, run with doctest in a separate process:
   - a correctness or security fix must not make any passing example fail;
   - any other fix must leave every example's result exactly the same;
   - a fix that edits the examples themselves is rejected, because then they can't check it.

The original script is never changed. The output goes to `results/`, which git ignores:
- `<script>.fixed.py`: the fixed script;
- `<script>.fix.diff`: the diff from the original;
- `<script>.fix_report.json`: every finding, and what happened to it and why.

Check 2 was added after a real failure. A security fix changed `eval` to `ast.literal_eval` without adding `import ast`, and it passed the docstring examples because none of them call that function.

## Setting up on another machine

1. Clone the repo and check out the branch with this file (`strict-scoring` at the time of writing).
2. Install Python 3.11 or newer. Nothing else is needed: `review.py` and `fix.py` use only the standard library.
3. Install Claude Code and log in. The scripts look for Claude Code in this order:
   - `$CLAUDE_CODE_PATH`;
   - `claude` on the PATH;
   - the copy inside the VS Code extension (`~/.vscode/extensions/anthropic.claude-code-*/resources/native-binary/`).
4. Try it:
   ```
   python review.py samples/binary_search.py --agent correctness
   python fix.py samples/dijkstra.py
   ```

An agent call costs about $0.05 with Claude Code's default model. A full `fix.py` run on one sample costs about $0.25. Use `--model` to pick a different model.

`local_llm/` needs Ollama and isn't needed to run anything.

## Results so far

Each sample script has one planted correctness bug and one planted issue for each of the other agents. They are listed in `samples/ANSWERS.md`, which is never sent to the agents.

| Script | Fixes applied | Docstring examples passing, before → after |
|---|---|---|
| `binary_search.py` | 4 | 2/3 → 3/3 |
| `merge_intervals.py` | 4 | 5/5 → 5/5 |
| `dijkstra.py` | 2 | 0/2 → 2/2 |

- Every planted issue was found by the agent responsible for it and fixed. No fix was rejected.
- I also checked the fixed scripts by hand against brute-force answers on 20,000 random inputs, and there were no mismatches. That check isn't part of the tool.

## Known limits and open problems

- **The docstring examples are a weak check.** They only cover the inputs someone wrote down. The bug in `merge_intervals.py` isn't caught by any of its examples, so a wrong fix there would get through. Most real code has no docstring examples at all. In that case `fix.py` can only check that the code compiles, defines its names and imports.
- **The tool only knows about one file.** The main goal is to find everything connected to the code being changed, such as callers and dependents in other files. That isn't built yet.
- **Ideas from the product goal that aren't built yet:**
  - a map of the product's connections, to see what a change affects;
  - checks in the style of test-driven development: a bug fix's test must fail before the fix and pass after it, and a refactor must keep behaviour identical;
  - delivery to clients as an MCP server.
- **The samples are small and well-known algorithms.** Before relying on any step, ask whether it would still work on a 2,000-line file with classes, side effects and no docstrings.

## How we work on this project

These are standing rules from the project owner:
- **Generalise.** Never fit a fix, threshold or rule to the shape of the sample files.
- **Research first.** Check the project's own data and look for existing work, such as repos, packages and papers, before building something. Reuse what exists where it fits.
- **Criticise decisions, including the owner's.** Then pick the best option and say why. Say what has been verified and what is a guess.
- **Keep to the direction that was agreed.** A side suggestion doesn't change it.
- **Show each change before making it.** Commit or push only when asked.
