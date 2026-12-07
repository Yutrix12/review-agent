# AI code review: accuracy against known bugs

This is a proof of concept for measuring an AI code reviewer against bugs whose locations are already known. It runs a three-stage review pipeline and two baselines over the same cases. It scores every finding against the known bugs, applies the suggested fixes, and runs the tests to see what the fixes actually did.

The model runs locally through Ollama (`qwen3:8b` by default). There's no API model yet.

## The datasets

I didn't plant the bugs myself. Both datasets come with their own list of known bugs.

| Dataset | What it is | Cases used |
|---|---|---|
| [QuixBugs](https://github.com/jkoppel/QuixBugs) | 40 small Python programs (classic algorithms), each with one bug on one line, plus corrected versions and pytest tests | 40 buggy + 40 clean |
| [reviewbench](https://github.com/KyleSau/reviewbench) | Small pull requests as diffs, with hand-labelled bugs (SQL injection, race condition, resource leak and so on) | 9 Python cases: 7 with 8 bugs, 2 clean |

Every QuixBugs program appears twice: once with its bug, and once with only the official fix applied. Both versions keep the same docstring and layout, so they differ in one line. Any finding on the clean version is a false positive by construction. That's the cleanest way I found to measure false positives without hand-labelling.

Each QuixBugs bug location comes from comparing the buggy program with its corrected version. I assigned the category of each bug by hand from that one-line fix, because the paper only publishes how many bugs of each type there are. Details are in [datasets/SOURCES.md](datasets/SOURCES.md).

## Setup

Python 3.11+, and Ollama running locally with the model pulled.

```powershell
py -3.11 -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
ollama pull qwen3:8b
```

## Running it

```powershell
python run_eval.py --seed 42                 # the reported run: test split
python run_eval.py --split dev --seed 7      # dev split, the only place to work on prompts
python run_eval.py --skip-llm                # linters only, no Ollama needed (about 30 s)
python run_eval.py --limit 4                 # smoke test on the first 4 cases
python run_eval.py --rescore runs/<run_id>   # re-score after labelling unmatched findings
python -m pytest                             # tests for the harness itself
```

A full test-split run made 258 LLM calls. On my laptop (RTX 5070 Laptop, 8 GB), plugged in with the Turbo power plan, the model generated about 48 tokens/s and the run took 33 minutes. On battery in the Silent plan it managed only about 12 tokens/s, which would take about two hours. LLM responses are cached in `.cache/llm/`, so re-running the same configuration takes seconds; `--no-cache` turns the cache off.

Settings (model, context size, timeouts, line tolerance) are in [config/eval.toml](config/eval.toml). The prompts are in [prompts/](prompts/).

## What gets compared

| System | What it is |
|---|---|
| Linters only (baseline a) | ruff (F, B, PLE, PLW, PERF), mypy with `--check-untyped-defs`, and bandit (without B101) |
| Plain LLM prompt (baseline b) | One short prompt ("find the bugs"), no verifier |
| LLM reviewer, before verifier | The structured reviewer prompt on its own |
| LLM reviewer + verifier | Reviewer findings that survive the verifier |
| Full pipeline | Linters + verified LLM findings |

The LLM sees the diff with new-file line numbers in a left-hand column, plus the PR title and description. QuixBugs programs are shown as new files, so the model sees the whole program, including the docstring that describes what it should do.

The verifier gets one call per finding. It quotes the cited code, says what that code literally does and what the description or docstring says it should do, and only then gives a verdict. An earlier version asked it to trace a concrete input by hand. On the dev split the 8B model invented those traces, so I dropped it (see [prompts/CHANGELOG.md](prompts/CHANGELOG.md)). A finding is kept only if three things hold:
- it points at a line the change actually adds
- the verifier says "confirmed"
- the quoted code really appears within 5 lines of the finding

The last check is done in code, not taken on the model's word.

## Results

These come from the first and only test-split run so far: `python run_eval.py --seed 42`, run `20261206-124012_test_seed42`. The prompts were frozen on the dev split before it started. It covered 69 cases with 38 known bugs (30 QuixBugs, 8 reviewbench) and 32 clean cases. The ranges in brackets are 95% intervals.

### How a bug counts as found

The first version of this README counted a bug as found when a finding landed within 3 lines of it with a compatible category. That rule turned out to credit findings that point at the right line but describe a different problem. Example from the dev split: for `pascal`, the bug is the inner `range(0, r)`, and the reviewer was credited for complaining about the outer loop two lines up.

The scorer now uses a strict rule. A finding still has to be within 3 lines of the bug, and something also has to show that it describes that bug. In order of strength:

1. A stored label for that exact finding/bug pair (`datasets/labels/match_labels.jsonl`).
2. The finding's own fix, applied alone, makes all of the program's tests pass.
3. A judge model (`llama3.1:8b`, a different family from the reviewer) compares the finding with the bug's description.

All 102 finding/bug pairs near a known bug in the dev and test runs are labelled, so every number below rests on labels. **The labels were written by Claude (claude-opus-5-5), not by a person.** Each has a one-line reason in the file, so they can be checked. The judge agreed with the labels on 66 of the 78 test pairs (Cohen's kappa 0.60). That isn't good enough to let it decide new pairs on its own yet, so the report flags any pair only the judge decided. Both scores are in every report.

### Accuracy

| System | Bugs found (strict) | Bugs found (old location rule) | False positives (strict) | Precision (strict) | Recall (strict) | Clean cases flagged |
|---|---|---|---|---|---|---|
| Linters only | 1 | 1 | 10 | 9% (2–38) | 3% (0–13) | 2/32 |
| Plain LLM prompt | 10 | 25 | 139 | 7% (4–12) | 26% (15–42) | 32/32 |
| LLM reviewer, before verifier | 9 | 22 | 87 | 9% (5–17) | 24% (13–39) | 29/32 |
| LLM reviewer + verifier | 7 | 9 | 17 | 29% (15–49) | 18% (9–33) | 8/32 |
| Full pipeline | 8 | 10 | 27 | 23% (12–39) | 21% (11–36) | 9/32 |

The old rule overstated recall by more than half. With `qwen3:8b` the reviewer really finds about a quarter of the known bugs, not 58%. Of the 22 "bugs found" it was credited with before, 15 were findings that sat on or near the buggy line but described something else. (The strict rule also credits 2 that the old rule missed because the category names didn't line up.)

This changes the verdict on the verifier. Under the old rule it looked as if the verifier threw out most real bugs (22 found before it, 9 after). Under the strict rule it drops 2 of 9 real ones while cutting false positives from 87 to 17. Most of what it "lost" before were findings that were never right. It is a useful filter, but the reviewer underneath it finds too little.

The plain one-line prompt still flags all 32 clean programs. The earlier README said its 73% QuixBugs recall suggested it had memorised QuixBugs. Under the strict rule that recall is 20% (6/30), about the same as the reviewer's, so there is no sign of memorisation in these numbers. On reviewbench, which the model can't have seen during training, the full pipeline found 3 of 8 bugs. Eight bugs is too few to read much into that.

The linters found exactly one bug, the `pickle.loads` on a cookie (bandit B301), and that bug is the only reason the full pipeline scores one more than the verifier alone.

### Fixes

The fix check doesn't depend on matching, so these numbers are unchanged:

| System | Bugs fixed (all tests pass) | Bugs with a fix applied | Clean programs broken by its fixes |
|---|---|---|---|
| Plain LLM prompt | 2/30 | 25/30 | 15/30 |
| LLM reviewer, before verifier | 6/30 | 28/30 | 16/30 |
| LLM reviewer + verifier | 3/30 | 10/30 | 6/30 |

Even when the reviewer has the right diagnosis, its fix usually doesn't make the tests pass. Without the verifier, the "fixes" for false positives broke about half of the correct programs. The verifier cuts that to 6, mostly by suggesting fewer fixes at all.

Precision is strict in a second sense too. Nobody has labelled the `unmatched_*.csv` files, so a real issue that isn't in the bug lists counts as a false positive. The full numbers, every finding/bug pair with its verdict and reason, and the list of missed bugs are in that run's `report.md`; `runs/` isn't checked in.

## Reading the results

Each run writes to `runs/<timestamp>_<split>_seed<seed>/`:

| File | What's in it |
|---|---|
| `report.md` | The full report: accuracy, per dataset, per category, fix check, verifier, cost, missed bugs |
| `dashboard.html` | The same numbers as a single self-contained page |
| `unmatched_<system>.csv` | Every finding that matched no known bug, with an empty `label` column |
| `findings/<system>.json` | Every finding with its match, explanation, suggested fix and verifier verdict |
| `llm_calls.jsonl` | One line per LLM call: stage, prompt size, tokens, time, cache hit |
| `results.json`, `scores.json` | Raw results and metrics, used by `--rescore` |

How the numbers are counted:

- A finding is a true positive if it's in the same file, within ±3 lines of a known bug, and is shown to describe that bug: by a stored label, by its own fix making the tests pass, or by the judge ([review_eval/evidence.py](review_eval/evidence.py)). Categories aren't used, because tools name them differently. Each bug can be matched once; a second finding on the same bug is a false positive.
- The old location-only rule (from reviewbench: same place and a compatible category, whatever the finding says) is still computed and shown next to the strict one for comparison. Its compatible categories are listed in [review_eval/matching.py](review_eval/matching.py).
- To label new pairs, add lines to `datasets/labels/match_labels.jsonl`; the report lists every pair near a bug with the judge's verdict and reason, and which ones no label covers. Labels are keyed by a hash of the case, the bug, the finding's place and its text, so a label is reused when the same finding comes back and stops applying when the reviewer says something different.
- Within each system, findings on the same spot with a compatible category are merged before scoring, so the pipeline isn't rewarded for combining two sources.
- Precision and recall come with 95% Wilson intervals. With 38 bugs in the test split, one bug is about 2.6 points of recall, so the intervals are wide. Treat small differences between systems as noise.
- The fix check (QuixBugs only) applies a system's suggested fixes to a copy of each program and runs that program's tests. A bug counts as fixed when all its tests pass afterwards. A test that passed before and fails afterwards is a new failure. A fix applied to a clean program is a fix for a false positive; if a test then fails, the "fix" broke working code.

Some false positives may be real issues nobody labelled. To account for those, fill in the `label` column of `unmatched_<system>.csv` with `real` or `noise`, then run `--rescore`. The report then shows an adjusted precision next to the strict one.

## Keeping the measurement honest

- The split is fixed in [datasets/splits.json](datasets/splits.json): 10 QuixBugs programs for dev and 30 for test, with all reviewbench cases held out in test. `--seed` only changes the LLM's sampling seed, so it can never move a test program into dev.
- Prompts may only be changed based on dev runs. Changes are logged in [prompts/CHANGELOG.md](prompts/CHANGELOG.md). Every report records each prompt's sha256 and how many test-split runs came before it, so tuning on the test set would be visible.
- The prompts don't mention QuixBugs, the bug list or any specific bug.
- An "oracle" check in the tests applies the official fixes through the same fix code, so a failure in the fix check can't be blamed on the harness.

## Known limitations

- QuixBugs is used in a lot of research, so `qwen3:8b` has very likely seen these programs and their fixes during training. That inflates recall on QuixBugs. reviewbench was published after the model was released, which is why the report shows the two datasets separately.
- QuixBugs bugs are single-line logic bugs in short algorithm functions. They say little about bugs that span files or depend on project context.
- reviewbench has only 8 bugs and no tests, so its numbers are very noisy and it gets no fix check. Linters only see files the diff creates, because the other reviewbench files exist only as diff hunks.
- The bug categories for QuixBugs are my labels. Because a "logic_error" finding can match any logic-bug type, a wrong label rarely changes a score, but it does change the per-category table.
- One run is one sample: the local model is deterministic for a given seed, but a different seed can give different findings.

## Layout

```
run_eval.py              one command for the whole evaluation
config/eval.toml         model, context size, timeouts, scoring tolerance
prompts/                 reviewer, plain baseline and verifier prompts, plus their changelog
datasets/                QuixBugs, reviewbench, the fixed split and where each came from
review_eval/
  datasets.py            loads both datasets into one case format
  linters.py             stage 1: ruff, mypy, bandit -> findings
  llm.py                 Ollama client, response cache, per-call log
  reviewer.py            stage 2 (and the plain baseline)
  verifier.py            stage 3 and the evidence check
  pipeline.py            runs the systems, merges duplicates, matches findings to bugs
  matching.py, metrics.py, diff.py, models.py   adapted from reviewbench
  fixcheck.py            applies fixes and runs the tests
  report.py              report.md and dashboard.html
scripts/                 one-off scripts that built ground_truth.json and clean_programs/
tests/                   tests for the harness
vendor_licenses/         licenses of the reused code and data
```
