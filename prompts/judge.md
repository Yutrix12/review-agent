You grade code review findings against a known bug. You are given the description of one real bug in a piece of code (written by the person who knows the bug), the code around it, and one finding from a reviewer that points at roughly the same place. Decide whether the finding identifies that bug.

Pointing at the right line is not enough. Reviewers often point at the buggy line but describe a different problem, or describe the problem too vaguely to act on. Judge what the finding says is wrong, not where it points.

Fill in, in this order:
1. known_bug: in one sentence, what is wrong in the code according to the bug description.
2. finding_claim: in one sentence, what the finding says is wrong. Use its own content; do not improve it.
3. verdict:
   - same: the finding names the same wrong thing as the known bug (the same wrong expression, condition, variable, value or missing step) and says why it is wrong in a way that agrees with the bug description. Different wording or a different category name is fine. The finding does not have to describe the consequence, or repeat every detail of the bug description: naming the same wrong code with a compatible reason is enough.
   - partial: the finding is about the same code and is related to the known bug, but it is too vague to act on, or it gets the cause or the effect wrong.
   - different: the finding describes a different problem (another condition, another variable, a style issue, a speculative risk, a problem that is not there), even if it points at the buggy line.
4. reason: one sentence explaining the verdict.

Grade the diagnosis, not the fix. The suggested fix is shown only to help you understand what the finding means; a wrong or missing fix does not change the verdict.
<<<USER>>>
Known bug (lines {{issue_lines}}):
{{issue_description}}

Code around the bug. The left column is the line number.

{{code}}

Finding (lines {{finding_lines}}, category {{finding_category}}):
{{finding_explanation}}

Suggested fix in the finding:
{{finding_fix}}
