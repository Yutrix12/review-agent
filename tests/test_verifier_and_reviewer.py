from review_eval.datasets import load_quixbugs
from review_eval.metrics import prf, wilson_interval
from review_eval.models import Finding
from review_eval.reviewer import parse_findings
from review_eval.verifier import evidence_found, location_in_change


def gcd_case():  # type: ignore[no-untyped-def]
    return next(c for c in load_quixbugs() if c.id == "qb-gcd-buggy")


def f(line: int, file: str = "python_programs/gcd.py") -> Finding:
    return Finding(file=file, line_start=line, line_end=line, category="logic_error", severity="high",
                   explanation="x")


def test_evidence_must_exist_near_the_finding() -> None:
    case = gcd_case()
    assert evidence_found(case, f(5), "return gcd(a % b, b)", window=5)
    assert evidence_found(case, f(5), "    5 +         return gcd(a % b, b)", window=5)  # rendered prefix
    assert evidence_found(case, f(5), "+        return gcd(a % b, b)", window=5)  # diff marker
    assert not evidence_found(case, f(5), "return gcd(b, a % b)", window=5)  # invented code
    assert not evidence_found(case, f(30), "return gcd(a % b, b)", window=5)  # too far away
    assert not evidence_found(case, f(5), "  ", window=5)


def test_location_must_be_in_the_change() -> None:
    case = gcd_case()
    assert location_in_change(case, f(5))
    assert not location_in_change(case, f(500))
    assert not location_in_change(case, f(5, file="other.py"))


def test_parse_findings_skips_malformed_items() -> None:
    data = {"findings": [
        {"file": "./a.py", "line_start": 3, "line_end": 2, "explanation": "e", "category": "off_by_one",
         "severity": "high", "suggested_fix": {"original": "", "replacement": ""}, "confidence": 7},
        {"file": "a.py", "line_start": "x"},
        "junk",
        {"file": "a.py", "line_start": 1, "line_end": 1, "explanation": "e", "category": "not-a-category",
         "severity": "high", "confidence": 0.5},
    ]}
    findings, rejected = parse_findings(data, source="t")
    assert rejected == 3
    (one,) = findings
    assert (one.file, one.line_start, one.line_end, one.confidence) == ("a.py", 2, 3, 1.0)
    assert one.suggested_fix is None  # empty fix dropped


def test_metrics_basics() -> None:
    p = prf(tp=3, fp=1, fn=1)
    assert p.precision == 0.75 and p.recall == 0.75 and p.f1 == 0.75
    assert prf(0, 0, 0).precision is None
    low, high = wilson_interval(3, 4) or (0.0, 0.0)
    assert 0.2 < low < 0.75 < high < 1.0
