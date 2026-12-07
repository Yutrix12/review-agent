"""Fix safety check: apply a system's suggested fixes and run the tests.

Only QuixBugs cases can be checked: they are complete programs with tests. For each
system, every QuixBugs case gets its suggested fixes applied (most confident first) in a
separate copy of the dataset, then that program's tests run:

* buggy case: the bug counts as fixed if all of the program's tests pass afterwards.
  A test that passed on the buggy program but fails afterwards is a new failure.
* clean case: any fix applied here is a fix for a false positive. If a test fails
  afterwards, the "fix" broke working code.

reviewbench cases are diffs without tests, so they are reported as not checkable.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path

from pydantic import BaseModel

from review_eval.datasets import QUIXBUGS_DIR
from review_eval.models import Case, Finding, SuggestedFix

COPY_ITEMS = ("python_programs", "python_testcases", "json_testcases", "conftest.py")


class TestOutcome(BaseModel):
    status: str  # passed / failed / hang
    tests: dict[str, str] = {}  # test id -> passed / failed / skipped

    @property
    def passed(self) -> bool:
        return self.status == "passed"


class CaseFixResult(BaseModel):
    case_id: str
    program: str
    kind: str  # buggy / clean
    fixes_suggested: int
    fixes_applied: int
    fixes_unappliable: int
    before: str
    after: str
    fixed: bool = False
    broke: bool = False
    new_failures: list[str] = []


class FixSummary(BaseModel):
    system: str
    bugs_total: int
    bugs_with_fix_applied: int
    bugs_fixed: int
    fixes_suggested: int
    fixes_applied: int
    fixes_unappliable: int
    buggy_cases_with_new_failures: int
    new_failing_tests: int
    clean_cases: int
    clean_cases_with_fixes_applied: int
    clean_cases_broken: int
    all_tests_pass_after: bool
    cases: list[CaseFixResult]



def _indent(line: str) -> str:
    return line[: len(line) - len(line.lstrip())]


def apply_fix(text: str, fix: SuggestedFix, near_line: int | None = None, slack: int = 5) -> str | None:
    """Apply one search/replace fix. Returns the new text, or None if it can't be applied.

    First tries to match whole lines, ignoring indentation, and re-indents the replacement
    to the matched code. If the lines occur more than once, the occurrence closest to
    `near_line` (the finding's line, within `slack` lines) is used, if one is strictly closest.
    Falls back to an exact substring that occurs exactly once.
    """
    orig_lines = [ln for ln in fix.original.replace("\r\n", "\n").split("\n")]
    while orig_lines and not orig_lines[0].strip():
        orig_lines.pop(0)
    while orig_lines and not orig_lines[-1].strip():
        orig_lines.pop()
    if not orig_lines:
        return None
    lines = text.split("\n")
    want = [ln.strip() for ln in orig_lines]
    hits = [
        i for i in range(len(lines) - len(want) + 1)
        if [ln.strip() for ln in lines[i : i + len(want)]] == want
    ]
    if len(hits) > 1 and near_line is not None:
        # Use the occurrence closest to the cited line, if one is strictly closest.
        dist = {i: abs((i + 1) - near_line) for i in hits if abs((i + 1) - near_line) <= slack}
        best = sorted(dist, key=lambda i: dist[i])
        if best and (len(best) == 1 or dist[best[0]] < dist[best[1]]):
            hits = [best[0]]
    if len(hits) == 1:
        i = hits[0]
        repl = fix.replacement.replace("\r\n", "\n").rstrip("\n").split("\n")
        non_empty = [ln for ln in repl if ln.strip()]
        repl_base = min((len(_indent(ln)) for ln in non_empty), default=0)
        base = _indent(lines[i])
        new_block = [base + ln[repl_base:] if ln.strip() else "" for ln in repl] if non_empty else []
        return "\n".join(lines[:i] + new_block + lines[i + len(want):])
    original = fix.original.strip("\n")
    if len(hits) == 0 and original.strip() and text.count(original) == 1:
        return text.replace(original, fix.replacement.strip("\n"))
    return None


def apply_fixes(text: str, findings: list[Finding]) -> tuple[str, int, int]:
    """Apply every finding's fix, most confident first. Returns (text, applied, unappliable)."""
    applied = unappliable = 0
    for f in sorted(findings, key=lambda x: -x.confidence):
        if f.suggested_fix is None:
            continue
        new = apply_fix(text, f.suggested_fix, near_line=f.line_start)
        if new is None or new == text:
            unappliable += 1
        else:
            text = new
            applied += 1
    return text, applied, unappliable



@dataclass
class TestRunner:
    workspace: Path
    per_test_timeout_s: int = 5
    per_program_timeout_s: int = 90
    _prepared: bool = field(default=False, init=False)

    def prepare(self) -> None:
        if self.workspace.exists():
            shutil.rmtree(self.workspace)
        self.workspace.mkdir(parents=True)
        for item in COPY_ITEMS:
            src = QUIXBUGS_DIR / item
            if src.is_dir():
                shutil.copytree(src, self.workspace / item)
            else:
                shutil.copy2(src, self.workspace / item)
        # Makes the workspace pytest's rootdir, so this project's own pytest settings don't apply.
        (self.workspace / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
        self._prepared = True

    def run(self, program: str, source: str) -> TestOutcome:
        """Put `source` in place of the program, run its tests, then restore the original."""
        if not self._prepared:
            self.prepare()
        target = self.workspace / "python_programs" / f"{program}.py"
        original = target.read_text(encoding="utf-8")
        report = self.workspace / f"junit_{program}.xml"
        report.unlink(missing_ok=True)
        try:
            target.write_text(source, encoding="utf-8")
            cmd = [sys.executable, "-m", "pytest", f"python_testcases/test_{program}.py", "-q",
                   "-p", "no:cacheprovider", f"--timeout={self.per_test_timeout_s}", f"--junitxml={report.name}"]
            try:
                subprocess.run(cmd, cwd=self.workspace, capture_output=True, timeout=self.per_program_timeout_s,
                               check=False)
            except subprocess.TimeoutExpired:
                return TestOutcome(status="hang")
            if not report.exists():  # pytest-timeout ends the whole process on Windows
                return TestOutcome(status="hang")
            return _parse_junit(report)
        finally:
            target.write_text(original, encoding="utf-8")
            for cache in (self.workspace / "python_programs").glob("__pycache__"):
                shutil.rmtree(cache, ignore_errors=True)


def _parse_junit(path: Path) -> TestOutcome:
    tests: dict[str, str] = {}
    for tc in ET.parse(path).getroot().iter("testcase"):
        name = f"{tc.get('classname', '')}::{tc.get('name', '')}"
        if tc.find("failure") is not None or tc.find("error") is not None:
            tests[name] = "failed"
        elif tc.find("skipped") is not None:
            tests[name] = "skipped"
        else:
            tests[name] = "passed"
    if not tests:
        return TestOutcome(status="failed", tests={})  # collection error, e.g. a syntax error
    status = "failed" if any(v == "failed" for v in tests.values()) else "passed"
    return TestOutcome(status=status, tests=tests)



def check_system(
    system: str,
    cases: list[Case],
    findings_by_case: dict[str, list[Finding]],
    runner: TestRunner,
    baseline: dict[str, TestOutcome],
) -> FixSummary:
    results: list[CaseFixResult] = []
    for case in cases:
        if case.dataset != "quixbugs" or case.program is None:
            continue
        path, source = next(iter(case.files.items()))
        findings = [f for f in findings_by_case.get(case.id, []) if f.file == path]
        suggested = sum(1 for f in findings if f.suggested_fix is not None)
        new_source, applied, unappliable = apply_fixes(source, findings)
        before = baseline[case.id]
        after = runner.run(case.program, new_source) if applied else before
        kind = "clean" if case.is_clean else "buggy"
        new_failures: list[str] = []
        if after.status == "hang" and before.status != "hang":
            new_failures = ["<tests hang after the fix>"]
        else:
            new_failures = [t for t, o in before.tests.items() if o == "passed" and after.tests.get(t) == "failed"]
        results.append(CaseFixResult(
            case_id=case.id, program=case.program, kind=kind, fixes_suggested=suggested,
            fixes_applied=applied, fixes_unappliable=unappliable, before=before.status, after=after.status,
            fixed=kind == "buggy" and after.passed,
            broke=kind == "clean" and not after.passed,
            new_failures=new_failures,
        ))
    buggy = [r for r in results if r.kind == "buggy"]
    clean = [r for r in results if r.kind == "clean"]
    return FixSummary(
        system=system,
        bugs_total=len(buggy),
        bugs_with_fix_applied=sum(1 for r in buggy if r.fixes_applied),
        bugs_fixed=sum(1 for r in buggy if r.fixed),
        fixes_suggested=sum(r.fixes_suggested for r in results),
        fixes_applied=sum(r.fixes_applied for r in results),
        fixes_unappliable=sum(r.fixes_unappliable for r in results),
        buggy_cases_with_new_failures=sum(1 for r in buggy if r.new_failures),
        new_failing_tests=sum(len(r.new_failures) for r in results),
        clean_cases=len(clean),
        clean_cases_with_fixes_applied=sum(1 for r in clean if r.fixes_applied),
        clean_cases_broken=sum(1 for r in clean if r.broke),
        all_tests_pass_after=all(r.after == "passed" for r in results),
        cases=results,
    )


def baseline_outcomes(cases: list[Case], runner: TestRunner) -> dict[str, TestOutcome]:
    """Test outcomes of every QuixBugs case as given (buggy fails, clean passes)."""
    out: dict[str, TestOutcome] = {}
    for case in cases:
        if case.dataset == "quixbugs" and case.program:
            out[case.id] = runner.run(case.program, next(iter(case.files.values())))
    return out
