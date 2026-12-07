"""Evidence that a finding near a known bug describes that bug (the strict matching rule).

For each finding/bug pair that is near enough, three sources are consulted, and the
strongest one available decides:

1. label: a stored verdict for exactly this pair (labels.py).
2. test: the finding's own suggested fix, applied alone, makes all of the program's tests
   pass. Only for cases with tests (QuixBugs). A fix that fixes the bug shows the finding
   found it; a fix that doesn't proves nothing either way (the diagnosis can be right and
   the fix wrong), so a failing test never rejects a pair on its own.
3. judge: a model compares the finding with the bug's description (judge.py).

The judge and the test are run even when a label decides, so the report can measure how
far they agree with the labels. Results are memoised per pair, so a finding shared by
several systems is judged and tested once.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from review_eval.fixcheck import TestRunner, apply_fix
from review_eval.judge import judge_pair
from review_eval.labels import MatchLabel, pair_key
from review_eval.llm import OllamaClient
from review_eval.models import Case, ExpectedIssue, Finding, MatchEvidence
from review_eval.prompts import Prompt


@dataclass
class EvidenceResolver:
    labels: dict[str, MatchLabel] = field(default_factory=dict)
    judge_client: OllamaClient | None = None
    judge_prompt: Prompt | None = None
    runner: TestRunner | None = None
    _memo: dict[str, MatchEvidence] = field(default_factory=dict, init=False)
    _fix_memo: dict[tuple[str, str], bool | None] = field(default_factory=dict, init=False)

    def __call__(self, case: Case, issue_index: int, finding: Finding) -> MatchEvidence:
        key = pair_key(case.id, issue_index, finding)
        if key not in self._memo:
            self._memo[key] = self._resolve(case, case.expected_issues[issue_index], key, finding)
        return self._memo[key]

    def _resolve(self, case: Case, issue: ExpectedIssue, key: str, finding: Finding) -> MatchEvidence:
        judge_verdict, judge_reason = None, ""
        if self.judge_client is not None and self.judge_prompt is not None:
            judge_verdict, judge_reason = judge_pair(self.judge_client, self.judge_prompt, case, issue, finding)
        test_fixed = self._fix_fixes_bug(case, finding)
        base = MatchEvidence(source="none", verdict="unknown", judge_verdict=judge_verdict,
                             judge_reason=judge_reason, test_fixed=test_fixed)
        label = self.labels.get(key)
        if label is not None:
            return base.model_copy(update={"source": "label", "verdict": label.verdict,
                                           "reason": f"{label.labeller}: {label.reason}"})
        if test_fixed:
            return base.model_copy(update={"source": "test", "verdict": "same",
                                           "reason": "its fix alone makes all of the program's tests pass"})
        if judge_verdict is not None and judge_verdict != "unknown":
            return base.model_copy(update={"source": "judge", "verdict": judge_verdict, "reason": judge_reason})
        return base.model_copy(update={"reason": judge_reason or "no label, no passing fix and no judge"})

    def _fix_fixes_bug(self, case: Case, finding: Finding) -> bool | None:
        """True if this finding's fix alone makes the program's tests pass; None if it can't be tried."""
        if self.runner is None or case.program is None or finding.suggested_fix is None or len(case.files) != 1:
            return None
        memo_key = (case.id, finding.suggested_fix.model_dump_json() + f"@{finding.line_start}")
        if memo_key not in self._fix_memo:
            source = next(iter(case.files.values()))
            new = apply_fix(source, finding.suggested_fix, near_line=finding.line_start)
            if new is None or new == source:
                self._fix_memo[memo_key] = None
            else:
                self._fix_memo[memo_key] = self.runner.run(case.program, new).passed
        return self._fix_memo[memo_key]
