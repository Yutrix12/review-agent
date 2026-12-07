"""Run every system on every case and score the results.

Systems compared (all scored the same way):
  linters       Stage 1 alone: ruff + mypy + bandit
  llm_plain     baseline: one plain prompt, no verifier
  llm_reviewer  Stage 2 alone: the structured reviewer prompt, before verification
  llm_verified  Stage 2 + Stage 3: reviewer findings that survived the verifier
  pipeline      the full system: linters + verified LLM findings

Within every system, findings that point at the same place with a compatible category
are merged first (see matching.dedupe), so no system is penalised for repeating itself
and the pipeline gets no special treatment.

Scoring uses the strict rule (near the bug and shown to describe it, see matching.py and
evidence.py) and also records the old location-only rule for comparison.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field

from review_eval.llm import OllamaClient
from review_eval.matching import dedupe, match_findings, match_strict
from review_eval.models import Case, CaseResult, Finding, MatchEvidence
from review_eval.prompts import Prompt
from review_eval.reviewer import review
from review_eval.verifier import verify

LLM_SYSTEMS = ("llm_plain", "llm_reviewer", "llm_verified")
ALL_SYSTEMS = ("linters", *LLM_SYSTEMS, "pipeline")
SYSTEM_LABELS = {
    "linters": "Linters only (baseline a)",
    "llm_plain": "Plain LLM prompt (baseline b)",
    "llm_reviewer": "LLM reviewer, before verifier",
    "llm_verified": "LLM reviewer + verifier",
    "pipeline": "Full pipeline (linters + reviewer + verifier)",
}
# Which LLM stages each system's cost is made of.
SYSTEM_STAGES = {
    "linters": (),
    "llm_plain": ("llm_plain",),
    "llm_reviewer": ("llm_reviewer",),
    "llm_verified": ("llm_reviewer", "verifier"),
    "pipeline": ("llm_reviewer", "verifier"),
}


@dataclass
class RawResults:
    """Unscored findings per system and case, plus errors."""

    findings: dict[str, dict[str, list[Finding]]] = field(default_factory=dict)
    errors: dict[str, dict[str, str]] = field(default_factory=dict)
    linter_seconds: float = 0.0


def run_llm_stages(
    cases: list[Case],
    client: OllamaClient,
    prompts: dict[str, Prompt],
    evidence_window: int,
    raw: RawResults,
    progress: Callable[[str], None] = print,
) -> None:
    for name in LLM_SYSTEMS:
        raw.findings.setdefault(name, {})
        raw.errors.setdefault(name, {})
    for n, case in enumerate(cases, 1):
        start = time.perf_counter()
        plain, err = review(client, case, prompts["baseline_plain"], "llm_plain")
        raw.findings["llm_plain"][case.id] = plain
        if err:
            raw.errors["llm_plain"][case.id] = err

        reviewed, err = review(client, case, prompts["reviewer"], "llm_reviewer")
        if err:
            raw.errors["llm_reviewer"][case.id] = err
            raw.errors["llm_verified"][case.id] = err
        for f in reviewed:
            f.verification = verify(client, case, f, prompts["verifier"], evidence_window)
        raw.findings["llm_reviewer"][case.id] = reviewed
        raw.findings["llm_verified"][case.id] = [f for f in reviewed if f.verification and f.verification.kept]
        kept = len(raw.findings["llm_verified"][case.id])
        progress(
            f"  [{n}/{len(cases)}] {case.id}: plain={len(plain)} reviewer={len(reviewed)} "
            f"verified={kept} ({time.perf_counter() - start:.0f}s)"
        )


# (case, issue_index, finding) -> evidence; evidence.EvidenceResolver is the real one.
Resolver = Callable[[Case, int, Finding], MatchEvidence]


def _no_evidence(case: Case, issue_index: int, finding: Finding) -> MatchEvidence:
    return MatchEvidence(source="none", verdict="unknown", reason="scored without evidence")


def _bind(resolve: Resolver, case: Case, findings: list[Finding]) -> Callable[[int, int], MatchEvidence]:
    def evidence(finding_index: int, issue_index: int) -> MatchEvidence:
        return resolve(case, issue_index, findings[finding_index])
    return evidence


def score(
    cases: list[Case], raw: RawResults, line_tolerance: int, resolver: Resolver | None = None
) -> dict[str, list[CaseResult]]:
    """Dedupe, combine and match. Returns CaseResults per system present in `raw`.

    Without a resolver no pair can be shown to describe its bug, so strict matches are
    empty; that is only useful when the matches themselves are not needed."""
    resolve = resolver or _no_evidence
    systems = dict(raw.findings)
    if "linters" in systems and "llm_verified" in systems:
        systems["pipeline"] = {
            c.id: systems["linters"].get(c.id, []) + systems["llm_verified"].get(c.id, []) for c in cases
        }
        raw.errors["pipeline"] = dict(raw.errors.get("llm_verified", {}))
    scored: dict[str, list[CaseResult]] = {}
    for name in ALL_SYSTEMS:
        if name not in systems:
            continue
        results = []
        for case in cases:
            error = raw.errors.get(name, {}).get(case.id)
            findings = dedupe(systems[name].get(case.id, []), line_tolerance)
            matches, candidates = match_strict(
                findings, case.expected_issues, _bind(resolve, case, findings), line_tolerance
            )
            results.append(
                CaseResult(
                    case_id=case.id,
                    status="error" if error else "ok",
                    error=error,
                    findings=findings,
                    matches=matches,
                    location_matches=match_findings(findings, case.expected_issues, line_tolerance),
                    candidates=candidates,
                )
            )
        scored[name] = results
    return scored
