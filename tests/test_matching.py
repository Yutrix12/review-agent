from review_eval.matching import categories_compatible, dedupe, match_findings
from review_eval.models import Category, ExpectedIssue, Finding, SuggestedFix


def issue(line: int, cat: str = "off_by_one", file: str = "a.py") -> ExpectedIssue:
    return ExpectedIssue(file=file, line_start=line, line_end=line, category=cat, severity="high",
                         description="a description that is long enough")


def finding(line: int, cat: str = "off_by_one", file: str = "a.py", conf: float = 0.5, **kw: object) -> Finding:
    return Finding(file=file, line_start=line, line_end=line, category=cat, severity="medium",
                   explanation="x", confidence=conf, **kw)  # type: ignore[arg-type]


def test_within_tolerance_matches_and_outside_does_not() -> None:
    assert len(match_findings([finding(13)], [issue(10)], line_tolerance=3)) == 1
    assert match_findings([finding(14)], [issue(10)], line_tolerance=3) == []


def test_file_must_match_after_normalisation() -> None:
    assert len(match_findings([finding(10, file="./a.py")], [issue(10, file="a.py")])) == 1
    assert match_findings([finding(10, file="b.py")], [issue(10)]) == []


def test_one_match_per_bug_closest_wins() -> None:
    m = match_findings([finding(12), finding(10)], [issue(10)])
    assert [(x.finding_index, x.issue_index) for x in m] == [(1, 0)]


def test_category_compatibility() -> None:
    assert categories_compatible(Category.LOGIC_ERROR, Category.OFF_BY_ONE)
    assert categories_compatible(Category.MISSING_CONDITION, Category.NULL_HANDLING)
    assert not categories_compatible(Category.LOGIC_ERROR, Category.SQL_INJECTION)
    assert not categories_compatible(Category.LOGIC_ERROR, Category.NULL_HANDLING)
    assert match_findings([finding(10, cat="sql_injection")], [issue(10)]) == []


def test_dedupe_keeps_most_confident_and_carries_fix_over() -> None:
    fix = SuggestedFix(original="a", replacement="b")
    linter = finding(10, cat="logic_error", conf=0.9)
    llm = finding(11, cat="off_by_one", conf=0.6, suggested_fix=fix)
    kept = dedupe([llm, linter])
    assert len(kept) == 1
    assert kept[0].confidence == 0.9 and kept[0].suggested_fix == fix
    assert linter.suggested_fix is None  # the shared original is not modified


def test_dedupe_keeps_findings_of_unrelated_categories() -> None:
    assert len(dedupe([finding(10, cat="logic_error"), finding(10, cat="sql_injection")])) == 2
