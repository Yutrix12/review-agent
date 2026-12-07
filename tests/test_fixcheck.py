from pathlib import Path

from review_eval.datasets import load_quixbugs
from review_eval.fixcheck import TestRunner, apply_fix, apply_fixes, baseline_outcomes, check_system
from review_eval.models import Finding, SuggestedFix

SRC = "def f(x):\n    if x:\n        return []\n    return []\n"


def test_whole_line_match_reindents_replacement() -> None:
    out = apply_fix("def g(a, b):\n    return g(a % b, b)\n",
                    SuggestedFix(original="return g(a % b, b)", replacement="        return g(b, a % b)"))
    assert out == "def g(a, b):\n    return g(b, a % b)\n"


def test_ambiguous_lines_resolved_by_nearest_line() -> None:
    fix = SuggestedFix(original="return []", replacement="return [x]")
    assert apply_fix(SRC, fix) is None  # occurs twice, no hint
    assert apply_fix(SRC, fix, near_line=4) == "def f(x):\n    if x:\n        return []\n    return [x]\n"


def test_substring_fallback_and_unappliable() -> None:
    assert apply_fix("y = a+b\n", SuggestedFix(original="a+b", replacement="a-b")) == "y = a-b\n"
    assert apply_fix("y = 1\n", SuggestedFix(original="z = 2", replacement="z = 3")) is None


def test_apply_fixes_counts_applied_and_unappliable() -> None:
    good = Finding(file="a.py", line_start=4, line_end=4, category="logic_error", severity="low",
                   explanation="x", confidence=0.9,
                   suggested_fix=SuggestedFix(original="return []", replacement="return [x]"))
    bad = good.model_copy(update={"confidence": 0.1,
                                  "suggested_fix": SuggestedFix(original="nope", replacement="x")})
    _, applied, unappliable = apply_fixes(SRC, [bad, good])
    assert (applied, unappliable) == (1, 1)


def test_fix_check_end_to_end(tmp_path: Path) -> None:
    """Official fix on gcd fixes the bug; a bad 'fix' on the clean twin breaks it."""
    cases = [c for c in load_quixbugs() if c.program == "gcd"]
    runner = TestRunner(tmp_path / "ws")
    base = baseline_outcomes(cases, runner)
    buggy = next(c for c in cases if not c.is_clean)
    clean = next(c for c in cases if c.is_clean)
    assert not base[buggy.id].passed and base[clean.id].passed

    def f(original: str, replacement: str) -> Finding:
        return Finding(file="python_programs/gcd.py", line_start=5, line_end=5, category="swapped_arguments",
                       severity="high", explanation="x", confidence=1.0,
                       suggested_fix=SuggestedFix(original=original, replacement=replacement))

    findings = {buggy.id: [f("return gcd(a % b, b)", "return gcd(b, a % b)")],
                clean.id: [f("return gcd(b, a % b)", "return gcd(a, b)")]}
    s = check_system("t", cases, findings, runner, base)
    assert s.bugs_fixed == 1 and s.clean_cases_broken == 1 and not s.all_tests_pass_after
