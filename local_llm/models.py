"""Data models shared by every part of the harness.

Adapted from reviewbench (https://github.com/KyleSau/reviewbench, MIT, commit 71104b4),
src/reviewbench/models.py. Changes: a wider category list (QuixBugs logic-bug types and
the categories linters report), suggested fixes, confidence and source on findings,
dataset and file contents on cases, and an LLM call record.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class Category(StrEnum):
    # Logic bugs (QuixBugs ground truth uses these).
    OFF_BY_ONE = "off_by_one"
    WRONG_OPERATOR = "wrong_operator"
    WRONG_VARIABLE = "wrong_variable"
    SWAPPED_ARGUMENTS = "swapped_arguments"
    WRONG_RETURN_VALUE = "wrong_return_value"
    MISSING_CONDITION = "missing_condition"
    NULL_HANDLING = "null_handling"
    LOGIC_ERROR = "logic_error"
    # Errors and resources.
    ERROR_HANDLING = "error_handling"
    SWALLOWED_EXCEPTION = "swallowed_exception"
    RESOURCE_LEAK = "resource_leak"
    RACE_CONDITION = "race_condition"
    # Security.
    SQL_INJECTION = "sql_injection"
    COMMAND_INJECTION = "command_injection"
    INSECURE_DESERIALIZATION = "insecure_deserialization"
    HARDCODED_SECRET = "hardcoded_secret"
    MISSING_AUTHORIZATION = "missing_authorization"
    SECURITY_OTHER = "security_other"
    # Efficiency and maintainability.
    N_PLUS_ONE_QUERY = "n_plus_one_query"
    PERFORMANCE = "performance"
    DUPLICATED_CODE = "duplicated_code"
    OTHER = "other"


class Severity(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


Dataset = Literal["quixbugs", "reviewbench", "swerebench"]


class Location(BaseModel):
    model_config = ConfigDict(extra="forbid")

    file: str
    line_start: int = Field(ge=1)
    line_end: int = Field(ge=1)


class ExpectedIssue(BaseModel):
    """One ground-truth defect. Line numbers refer to the version of the file under review.

    `file`/`line_start`/`line_end` is the main location. A defect whose fix touches several
    places (common in real projects) lists the others in `other_locations`; a finding near
    any of them is near the defect.
    """

    model_config = ConfigDict(extra="forbid")

    file: str
    line_start: int = Field(ge=1)
    line_end: int = Field(ge=1)
    category: Category
    severity: Severity
    description: str = Field(min_length=20)
    other_locations: list[Location] = Field(default_factory=list)

    @model_validator(mode="after")
    def _check_range(self) -> ExpectedIssue:
        for loc in self.locations():
            if loc.line_end < loc.line_start:
                raise ValueError(f"line_end {loc.line_end} < line_start {loc.line_start}")
        return self

    def locations(self) -> list[Location]:
        return [Location(file=self.file, line_start=self.line_start, line_end=self.line_end), *self.other_locations]


class SweTask(BaseModel):
    """How to run a SWE-rebench task: its image, test command, tests and patches."""

    model_config = ConfigDict(extra="forbid")

    instance_id: str
    repo: str
    base_commit: str
    image: str
    test_cmd: str
    fail_to_pass: list[str]
    pass_to_pass: list[str]
    test_patch: str
    fix_patch: str
    license: str | None = None


class Case(BaseModel):
    """One unit of review: a change (as a unified diff) plus its ground truth.

    QuixBugs programs are presented as new files, so the whole program is under review.
    `files` holds the full text of every file whose complete content is known; linters and
    the fix check can only work on those.
    """

    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=r"^[a-z0-9]+(-[a-z0-9]+)*$")
    dataset: Dataset
    title: str
    description: str
    diff: str
    expected_issues: list[ExpectedIssue]
    files: dict[str, str] = Field(default_factory=dict)
    program: str | None = None  # QuixBugs program name, used to run its tests
    task: SweTask | None = None  # SWE-rebench: how to run this case's project

    @property
    def is_clean(self) -> bool:
        return not self.expected_issues


class SuggestedFix(BaseModel):
    original: str  # exact existing code to replace
    replacement: str


class Finding(BaseModel):
    """One review comment, from a linter or an LLM."""

    file: str
    line_start: int = Field(ge=1)
    line_end: int = Field(ge=1)
    category: Category
    severity: Severity
    explanation: str
    suggested_fix: SuggestedFix | None = None
    confidence: float = Field(default=0.5, ge=0.0, le=1.0)
    source: str = "unknown"  # ruff / mypy / bandit / llm_plain / llm_reviewer
    rule: str | None = None  # linter rule id
    verification: Verification | None = None
    evidence: FindingEvidence | None = None

    @model_validator(mode="after")
    def _order_range(self) -> Finding:
        # Models occasionally emit a reversed range; normalise rather than reject.
        if self.line_end < self.line_start:
            self.line_start, self.line_end = self.line_end, self.line_start
        return self


EvidenceLevel = Literal["reproduced", "cited", "suspected", "not_reproduced"]
IntentSource = Literal["universal", "docstring_or_comment", "type_hint", "name_or_signature", "caller_usage",
                       "existing_test", "none"]


class FindingEvidence(BaseModel):
    """What backs a correctness finding up.

    level:
      reproduced      a generated test fails in the project's own environment, the failure comes
                      from the code under review, and the test's expectation follows from the cited intent
      cited           the intent it relies on is quoted and the quote really is in the code shown,
                      but it was not reproduced (no environment, or the test couldn't be set up)
      suspected       neither
      not_reproduced  a test that exercised the claimed trigger ran and passed: the code did what
                      was intended there, which counts against the claim
    """

    level: EvidenceLevel
    intent_source: IntentSource = "none"
    intent_quote: str = ""
    quote_found: bool = False
    trigger: str = ""
    test_code: str = ""
    test_path: str = ""
    test_outcome: str = ""  # failed / passed / setup_error / timeout / not_run
    test_output: str = ""
    check_reason: str = ""
    passes_on_fixed: bool | None = None  # the reproducing test, run against the known fix (benchmarks only)


class Verification(BaseModel):
    verdict: Literal["confirmed", "refuted", "uncertain", "error"]
    evidence_quote: str = ""
    reasoning: str = ""
    evidence_found: bool = False  # the quote really appears near the cited lines
    kept: bool = False
    drop_reason: str | None = None


Finding.model_rebuild()  # resolves the forward references above


DefectVerdict = Literal["same", "partial", "different", "unknown"]
EvidenceSource = Literal["label", "test", "judge", "none"]


class MatchEvidence(BaseModel):
    """Whether a finding near a known bug describes that bug, and what says so.

    `verdict` is the deciding one: a stored label if there is one, else a passing
    single-fix test, else the judge. The judge's and the test's own results are kept
    even when a label decides, so their agreement with the labels can be measured.
    """

    source: EvidenceSource
    verdict: DefectVerdict
    reason: str = ""
    judge_verdict: DefectVerdict | None = None
    judge_reason: str = ""
    test_fixed: bool | None = None  # None: no fix, fix not appliable, or no tests


class Match(BaseModel):
    finding_index: int
    issue_index: int
    evidence: MatchEvidence | None = None


CaseStatus = Literal["ok", "error"]


class CaseResult(BaseModel):
    """What one system reported for one case, and how it was matched.

    `matches` is the strict result: near the bug and shown to describe it.
    `location_matches` is the old rule (right file, within the line tolerance, compatible
    category), kept for comparison. `candidates` is every finding/bug pair near enough to
    be considered, with its evidence, including the rejected ones.
    """

    case_id: str
    status: CaseStatus = "ok"
    error: str | None = None
    findings: list[Finding] = Field(default_factory=list)
    matches: list[Match] = Field(default_factory=list)
    location_matches: list[Match] = Field(default_factory=list)
    candidates: list[Match] = Field(default_factory=list)


class LLMCall(BaseModel):
    """One row of llm_calls.jsonl."""

    stage: str
    case_id: str
    model: str
    prompt_sha256: str
    prompt_chars: int
    prompt_tokens: int = 0
    output_tokens: int = 0
    duration_s: float = 0.0
    cached: bool = False
    attempt: int = 1  # 2 = retry after a reply cut off at the output limit
    ok: bool = True
    error: str | None = None
    cost_usd: float = 0.0  # set by the coding assistant (Claude Code reports it); 0 for the local model
