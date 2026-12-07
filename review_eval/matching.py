"""Decide which findings hit which ground-truth issues.

Two rules are computed side by side.

Location rule (adapted from reviewbench, https://github.com/KyleSau/reviewbench, MIT,
commit 71104b4, src/reviewbench/matching.py): a finding matches an issue when it is in the
same file, its line range overlaps the issue's range widened by ``line_tolerance``, and the
categories are compatible. This rule credits a finding on the right line that describes a
different problem, so it overstates what a reviewer found. It is kept for comparison.

Strict rule (the reported one): the finding must be near the issue (same file, within the
tolerance; category is not used, since tools name categories differently) AND evidence must
show it describes that issue: a stored label, its own fix making the issue's failing tests
pass, or a judge model comparing it with the issue's description. See evidence.py.

Both rules are one-to-one. Candidate pairs are sorted by line distance and assigned
greedily, so the closest acceptable finding wins an issue, and a second finding about the
same issue counts as a false positive. Under the strict rule a rejected close finding does
not block a farther one that is accepted.
"""

from __future__ import annotations

from collections.abc import Callable

from review_eval.diff import normalize_path
from review_eval.models import Category, ExpectedIssue, Finding, Match, MatchEvidence

DEFAULT_LINE_TOLERANCE = 3

C = Category

# The specific logic-bug types are all kinds of logic error, and a reviewer that says
# "logic error" on the right line has found the bug. Every other pair is listed
# explicitly; each one added makes the matcher more lenient.
_LOGIC_SUBTYPES = (
    C.OFF_BY_ONE,
    C.WRONG_OPERATOR,
    C.WRONG_VARIABLE,
    C.SWAPPED_ARGUMENTS,
    C.WRONG_RETURN_VALUE,
    C.MISSING_CONDITION,
)

COMPATIBLE_CATEGORIES: frozenset[frozenset[Category]] = frozenset(
    {frozenset({C.LOGIC_ERROR, sub}) for sub in _LOGIC_SUBTYPES}
    | {
        frozenset({C.OFF_BY_ONE, C.WRONG_OPERATOR}),  # boundary comparisons (< vs <=)
        frozenset({C.MISSING_CONDITION, C.NULL_HANDLING}),  # missing None/empty check
        frozenset({C.SWALLOWED_EXCEPTION, C.ERROR_HANDLING}),
        frozenset({C.N_PLUS_ONE_QUERY, C.PERFORMANCE}),
    }
)


def categories_compatible(a: Category, b: Category) -> bool:
    return a == b or frozenset({a, b}) in COMPATIBLE_CATEGORIES


def line_distance(finding: Finding, issue: ExpectedIssue) -> int:
    """0 if the ranges overlap, otherwise the gap in lines between them."""
    if finding.line_end < issue.line_start:
        return issue.line_start - finding.line_end
    if finding.line_start > issue.line_end:
        return finding.line_start - issue.line_end
    return 0


def is_near(finding: Finding, issue: ExpectedIssue, line_tolerance: int) -> bool:
    return (
        normalize_path(finding.file) == normalize_path(issue.file)
        and line_distance(finding, issue) <= line_tolerance
    )


def is_candidate(finding: Finding, issue: ExpectedIssue, line_tolerance: int) -> bool:
    """The location rule: near, with a compatible category."""
    return is_near(finding, issue, line_tolerance) and categories_compatible(finding.category, issue.category)


def match_findings(
    findings: list[Finding],
    issues: list[ExpectedIssue],
    line_tolerance: int = DEFAULT_LINE_TOLERANCE,
) -> list[Match]:
    """Location rule: one-to-one matches by place and category alone."""
    candidates = [
        (line_distance(f, issue), fi, ii)
        for fi, f in enumerate(findings)
        for ii, issue in enumerate(issues)
        if is_candidate(f, issue, line_tolerance)
    ]
    candidates.sort()  # by distance, then index, so ties resolve the same way every run
    used_findings: set[int] = set()
    used_issues: set[int] = set()
    matches: list[Match] = []
    for _, fi, ii in candidates:
        if fi in used_findings or ii in used_issues:
            continue
        used_findings.add(fi)
        used_issues.add(ii)
        matches.append(Match(finding_index=fi, issue_index=ii))
    return sorted(matches, key=lambda m: m.finding_index)


# Called with (finding_index, issue_index); returns why the pair is or isn't the same defect.
EvidenceFn = Callable[[int, int], MatchEvidence]


def match_strict(
    findings: list[Finding],
    issues: list[ExpectedIssue],
    evidence: EvidenceFn,
    line_tolerance: int = DEFAULT_LINE_TOLERANCE,
) -> tuple[list[Match], list[Match]]:
    """Strict rule. Returns (matches, candidates).

    Every near pair gets its evidence looked up (also the ones that end up unused), so the
    report can show what was rejected and how well the judge agrees with the labels.
    A pair is accepted only when the deciding verdict is "same".
    """
    near = sorted(
        (line_distance(f, issue), fi, ii)
        for fi, f in enumerate(findings)
        for ii, issue in enumerate(issues)
        if is_near(f, issue, line_tolerance)
    )
    candidates = [Match(finding_index=fi, issue_index=ii, evidence=evidence(fi, ii)) for _, fi, ii in near]
    used_findings: set[int] = set()
    used_issues: set[int] = set()
    matches: list[Match] = []
    for c in candidates:
        if c.finding_index in used_findings or c.issue_index in used_issues:
            continue
        if c.evidence is None or c.evidence.verdict != "same":
            continue
        used_findings.add(c.finding_index)
        used_issues.add(c.issue_index)
        matches.append(c)
    return sorted(matches, key=lambda m: m.finding_index), candidates


def dedupe(findings: list[Finding], line_tolerance: int = DEFAULT_LINE_TOLERANCE) -> list[Finding]:
    """Merge findings that point at the same place with a compatible category.

    Keeps the most confident one. Used inside each system so that, for example, ruff and
    the LLM reporting the same line count once in the combined pipeline. If the kept
    finding has no suggested fix and a merged one does, the fix is carried over (on a copy,
    since findings are shared between systems).
    """
    kept: list[Finding] = []
    for f in sorted(findings, key=lambda x: -x.confidence):
        dup_index = next(
            (
                i for i, k in enumerate(kept)
                if normalize_path(f.file) == normalize_path(k.file)
                and f.line_start <= k.line_end + line_tolerance
                and k.line_start <= f.line_end + line_tolerance
                and categories_compatible(f.category, k.category)
            ),
            None,
        )
        if dup_index is None:
            kept.append(f)
        elif kept[dup_index].suggested_fix is None and f.suggested_fix is not None:
            kept[dup_index] = kept[dup_index].model_copy(update={"suggested_fix": f.suggested_fix})
    return sorted(kept, key=lambda x: (normalize_path(x.file), x.line_start))
