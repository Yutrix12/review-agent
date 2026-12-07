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

| System | Bugs found | False positives | Precision | Recall | F1 | Clean cases flagged |
|---|---|---|---|---|---|---|
| Linters only | 1 | 10 | 9% (2–38) | 3% (0–13) | 4% | 2/32 |
| Plain LLM prompt | 25 | 124 | 17% (12–24) | 66% (50–79) | 27% | 32/32 |
| LLM reviewer, before verifier | 22 | 74 | 23% (16–32) | 58% (42–72) | 33% | 29/32 |
| LLM reviewer + verifier | 9 | 15 | 38% (21–57) | 24% (13–39) | 29% | 8/32 |
| Full pipeline | 10 | 25 | 29% (16–45) | 26% (15–42) | 27% | 9/32 |

I hoped the pipeline would find every known bug and that its fixes would leave the code with fewer problems, not more. With `qwen3:8b` it does neither.

The verifier works as a noise filter, but it throws out most of the real bugs along with the noise. It dropped 73 of the reviewer's 96 findings. False positives fell from 74 to 15, and the clean programs flagged fell from 29 to 8. But bugs found also fell from 22 to 9. The precision gain is inside the overlap of the intervals; the recall loss is not. It kept 3 of the 4 swapped-argument bugs but dropped every wrong-operator and wrong-return-value bug the reviewer had found. The dev split showed the same pattern (8 bugs found before the verifier, 3 after), so it isn't something I tuned into the prompts.

The plain one-line prompt found the most bugs. It also flagged all 32 clean programs. The linters found exactly one bug, the `pickle.loads` on a cookie (bandit B301), and that bug is the only reason the full pipeline scores one more than the verifier alone.

The fix check is the weakest part of the results:

| System | Bugs fixed (all tests pass) | Bugs with a fix applied | Clean programs broken by its fixes |
|---|---|---|---|
| Plain LLM prompt | 2/30 | 25/30 | 15/30 |
| LLM reviewer, before verifier | 6/30 | 28/30 | 16/30 |
| LLM reviewer + verifier | 3/30 | 10/30 | 6/30 |

Even when the reviewer points at the right line, its fix usually doesn't make the tests pass. Without the verifier, the "fixes" for false positives broke about half of the correct programs. The verifier cuts that to 6, mostly by suggesting fewer fixes at all.

On reviewbench, which the model can't have seen during training, the full pipeline found 4 of 8 bugs with 4 false positives. On QuixBugs it found 6 of 30. The plain prompt goes the other way: 73% recall on QuixBugs and 38% on reviewbench, which fits it having memorised QuixBugs. Eight bugs is too few to read much into either number.

These precision figures are strict. Nobody has labelled the `unmatched_*.csv` files yet, so any real issue that isn't in the bug lists counts as a false positive. The full numbers, the per-category table and the list of missed bugs are in that run's `report.md`; `runs/` isn't checked in.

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

- A finding is a true positive if it's in the same file, within ±3 lines of a known bug, and has a compatible category. Each bug can be matched once; a second finding on the same bug is a false positive. The matcher comes from reviewbench and is unchanged.
- Compatible categories are listed in [review_eval/matching.py](review_eval/matching.py). The main allowance is that a "logic_error" finding can match any of the specific logic-bug types (off-by-one, wrong operator, wrong variable, swapped arguments, wrong return value, missing condition). It never matches a security bug.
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
