"""Judge: does a finding near a known bug describe that bug?

Reference-guided: the judge sees the bug's ground-truth description, so it compares two
statements instead of having to find the bug itself. It runs on a model from a different
family than the reviewer (config [judge]), so the reviewer's model is not grading its own
output. Its agreement with stored labels is reported with every run; it is a measurement
aid, and the report says when it can't be trusted.
"""

from __future__ import annotations

from typing import Any

from review_eval.diff import normalize_path
from review_eval.llm import OllamaClient
from review_eval.models import Case, DefectVerdict, ExpectedIssue, Finding
from review_eval.prompts import Prompt
from review_eval.verifier import new_side_lines

CONTEXT_LINES = 8


def judge_schema() -> dict[str, Any]:
    """Both one-sentence summaries come before the verdict (generation order), so the model
    has to state what each side says before comparing them."""
    return {
        "type": "object",
        "properties": {
            "known_bug": {"type": "string"},
            "finding_claim": {"type": "string"},
            "verdict": {"type": "string", "enum": ["same", "partial", "different"]},
            "reason": {"type": "string"},
        },
        "required": ["known_bug", "finding_claim", "verdict", "reason"],
    }


def code_around(case: Case, issue: ExpectedIssue, finding: Finding, context: int = CONTEXT_LINES) -> str:
    """Numbered new-file lines covering the bug and the finding, plus `context` lines."""
    lines = new_side_lines(case).get(normalize_path(issue.file), {})
    lo = min(issue.line_start, finding.line_start) - context
    hi = max(issue.line_end, finding.line_end) + context
    shown = [f"{n:4d}  {lines[n]}" for n in sorted(lines) if lo <= n <= hi]
    return "\n".join(shown) if shown else "(code not available)"


def judge_pair(
    client: OllamaClient, prompt: Prompt, case: Case, issue: ExpectedIssue, finding: Finding
) -> tuple[DefectVerdict, str]:
    fix = finding.suggested_fix
    user = prompt.render(
        issue_lines=f"{issue.line_start}-{issue.line_end}",
        issue_description=issue.description,
        code=code_around(case, issue, finding),
        finding_lines=f"{finding.line_start}-{finding.line_end}",
        finding_category=finding.category.value,
        finding_explanation=finding.explanation,
        finding_fix=f"replace:\n{fix.original}\nwith:\n{fix.replacement}" if fix else "(none)",
    )
    result = client.chat("judge", case.id, prompt.system, user, judge_schema())
    if result.data is None:
        return "unknown", f"judge call failed: {result.call.error}"
    verdict = str(result.data.get("verdict", ""))
    if verdict not in ("same", "partial", "different"):
        return "unknown", f"judge gave no valid verdict: {verdict!r}"
    return verdict, str(result.data.get("reason", ""))  # type: ignore[return-value]
