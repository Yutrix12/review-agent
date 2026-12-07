# Prompt changes

Prompts may be changed only on the evidence of dev-split runs (`--split dev`). Every run's report records each prompt's sha256 and how many test-split runs came before it.

## 2026-12-05

- First versions of `reviewer.md`, `baseline_plain.md` and `verifier.md`.
- `verifier.md` v2, made after a 2-case dev smoke run (`bucketsort`). The verifier rejected a correct finding without tracing the code: it asserted that `enumerate(arr)` was correct. It now has to write out a concrete input, the expected behaviour and the actual behaviour before giving its verdict, and the JSON schema enforces that order.

## 2026-12-06

- Dev run with verifier v2 (seed 7, 10 dev bugs): reviewer 7 TP / 26 FP; after the verifier 4 TP / 4 FP (3 true positives lost). Its traces were often invented. For `sqrt` it reported that a loop which never terminates returned 1.4167. For `sieve` it picked the input 2, where the bug can't show.
- `verifier.md` v3: the verifier no longer simulates execution. It quotes the cited code, says what that code literally does and what the description or docstring says it should do, then decides whether the code backs up the claim. This is what the original spec asks for (drop findings that can't be backed up with evidence from the code).
- Dev run with verifier v3: reviewer 8 TP / 27 FP; after the verifier 3 TP / 3 FP (5 true positives lost). That's within noise of v2 at 10 bugs.
- **Prompts frozen here**, before the first test-split run. I stopped tuning so as not to overfit 10 dev bugs. Both versions show the same pattern: with an 8B model, the verifier raises precision and cuts recall by about half.

## 2026-12-07

- Scoring changed from location-only to strict (see `review_eval/matching.py`): a finding near a known bug counts only if a label, a passing single-fix test or the judge shows it describes that bug. Labels for all 102 near pairs in the dev and test runs are in `datasets/labels/match_labels.jsonl`. They were written by Claude (claude-opus-5-5), not by a person, and are marked as such.
- `judge.md` v1: reference-guided judge on `llama3.1:8b` (a different model family from the reviewer). On the 24 dev pairs it agreed with the labels on 19 (Cohen's kappa 0.57). Its mistakes were mostly calling a correct finding "partial" because the finding didn't restate the bug's consequence.
- `judge.md` v2, made on dev only: "same" no longer requires the finding to describe the consequence or every detail. Dev agreement unchanged (19/24, kappa 0.57). **Judge prompt frozen here.** Since it is below kappa 0.6, the judge is not trusted to decide pairs on its own: reported numbers rest on labels, and the report flags any pair the judge decided alone.
