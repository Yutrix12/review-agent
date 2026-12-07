from pathlib import Path

import pytest

from review_eval.evidence import EvidenceResolver
from review_eval.labels import MatchLabel, load_labels, pair_key
from review_eval.matching import match_strict
from review_eval.metrics import cohen_kappa
from review_eval.models import Case, ExpectedIssue, Finding, MatchEvidence


def issue(line: int) -> ExpectedIssue:
    return ExpectedIssue(file="a.py", line_start=line, line_end=line, category="off_by_one", severity="high",
                         description="a description that is long enough")


def finding(line: int, text: str = "x", cat: str = "other") -> Finding:
    return Finding(file="a.py", line_start=line, line_end=line, category=cat, severity="medium",  # type: ignore[arg-type]
                   explanation=text)


def ev(verdict: str) -> MatchEvidence:
    return MatchEvidence(source="judge", verdict=verdict)  # type: ignore[arg-type]


def test_strict_needs_same_verdict_and_ignores_category() -> None:
    fs, iss = [finding(10, cat="sql_injection")], [issue(10)]
    assert len(match_strict(fs, iss, lambda fi, ii: ev("same"))[0]) == 1
    for verdict in ("partial", "different", "unknown"):
        matches, candidates = match_strict(fs, iss, lambda fi, ii, v=verdict: ev(v))
        assert matches == [] and len(candidates) == 1


def test_rejected_close_finding_does_not_block_a_farther_accepted_one() -> None:
    fs = [finding(10, "wrong reason"), finding(12, "right reason")]
    matches, candidates = match_strict(fs, [issue(10)], lambda fi, ii: ev("same" if fi == 1 else "different"))
    assert [(m.finding_index, m.issue_index) for m in matches] == [(1, 0)]
    assert len(candidates) == 2


def test_far_findings_are_not_candidates() -> None:
    matches, candidates = match_strict([finding(20)], [issue(10)], lambda fi, ii: ev("same"), line_tolerance=3)
    assert matches == [] and candidates == []


def test_cohen_kappa() -> None:
    assert cohen_kappa([]) is None
    assert cohen_kappa([(True, True), (False, False)]) == 1.0
    assert cohen_kappa([(True, True), (True, True)]) is None  # no variation: undefined
    assert cohen_kappa([(True, False), (False, True)]) == -1.0


def test_pair_key_depends_on_text_and_place_not_whitespace() -> None:
    a = pair_key("c", 0, finding(10, "off by  one"))
    assert a == pair_key("c", 0, finding(10, "off by one"))
    assert a != pair_key("c", 0, finding(11, "off by one"))
    assert a != pair_key("c", 0, finding(10, "wrong operator"))
    assert a != pair_key("c", 1, finding(10, "off by one"))


def _case() -> Case:
    return Case(id="c", dataset="reviewbench", title="t", description="d", diff="", expected_issues=[issue(10)])


def test_label_decides_before_judge_and_tests() -> None:
    f = finding(10, "text")
    label = MatchLabel(key=pair_key("c", 0, f), case_id="c", issue_index=0, verdict="different",
                       reason="describes another condition", labeller="someone")
    got = EvidenceResolver(labels={label.key: label})(_case(), 0, f)
    assert got.source == "label" and got.verdict == "different"


def test_no_evidence_leaves_pair_unresolved() -> None:
    got = EvidenceResolver()(_case(), 0, finding(10))
    assert got.source == "none" and got.verdict == "unknown"


def test_conflicting_labels_are_refused(tmp_path: Path) -> None:
    base = {"key": "k", "case_id": "c", "issue_index": 0, "reason": "r", "labeller": "x"}
    lines = [MatchLabel(**base, verdict="same").model_dump_json(),  # type: ignore[arg-type]
             MatchLabel(**base, verdict="different").model_dump_json()]  # type: ignore[arg-type]
    path = tmp_path / "labels.jsonl"
    path.write_text("\n".join(lines), encoding="utf-8")
    with pytest.raises(SystemExit):
        load_labels(path)
