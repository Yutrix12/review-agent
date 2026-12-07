import difflib
import json

from review_eval.datasets import QUIXBUGS_DIR, load_cases, load_quixbugs, load_reviewbench
from review_eval.diff import parse_diff


def test_case_counts() -> None:
    qb = load_quixbugs()
    assert len(qb) == 80
    assert sum(len(c.expected_issues) for c in qb) == 40
    rb = load_reviewbench()
    assert len(rb) == 9
    assert sum(len(c.expected_issues) for c in rb) == 8
    assert sum(c.is_clean for c in rb) == 2


def test_labels_point_at_the_buggy_code() -> None:
    bugs = json.loads((QUIXBUGS_DIR / "ground_truth.json").read_text(encoding="utf-8"))["bugs"]
    for bug in bugs:
        lines = (QUIXBUGS_DIR / "python_programs" / f"{bug['program']}.py").read_text(encoding="utf-8").split("\n")
        if bug["kind"] == "changed_line":
            labelled = "\n".join(lines[bug["line_start"] - 1 : bug["line_end"]])
            assert labelled == bug["buggy_code"], bug["program"]


def test_clean_twin_differs_only_at_the_bug() -> None:
    by_id = {c.id: c for c in load_quixbugs()}
    for case in by_id.values():
        if case.is_clean:
            continue
        clean = by_id[case.id.replace("-buggy", "-clean")]
        buggy_lines = next(iter(case.files.values())).split("\n")
        clean_lines = next(iter(clean.files.values())).split("\n")
        issue = case.expected_issues[0]
        ops = difflib.SequenceMatcher(a=buggy_lines, b=clean_lines, autojunk=False).get_opcodes()
        changed = [(i1, i2) for tag, i1, i2, _, _ in ops if tag != "equal"]
        assert len(changed) == 1, case.id
        i1, i2 = changed[0]  # 0-based [i1, i2) in the buggy file; i1 == i2 for an inserted line
        assert issue.line_start - 1 <= i1 + 1 and max(i2, i1 + 1) <= issue.line_end + 1, case.id


def test_split_is_disjoint_and_reviewbench_is_held_out() -> None:
    dev = {c.program for c in load_cases("dev")}
    test_cases = load_cases("test")
    test = {c.program for c in test_cases if c.dataset == "quixbugs"}
    assert len(dev) == 10 and len(test) == 30
    assert not dev & test
    assert all(c.dataset == "quixbugs" for c in load_cases("dev"))
    assert sum(c.dataset == "reviewbench" for c in test_cases) == 9


def test_quixbugs_cases_are_whole_new_files() -> None:
    case = next(c for c in load_quixbugs() if c.id == "qb-gcd-buggy")
    (f,) = parse_diff(case.diff)
    assert f.is_new
    assert len(f.added_lines()) == len(case.files[f.path].rstrip("\n").split("\n"))
