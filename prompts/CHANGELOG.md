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
