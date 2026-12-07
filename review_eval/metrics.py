"""Turn matched results into precision, recall and F1.

Adapted from reviewbench (https://github.com/KyleSau/reviewbench, MIT, commit 71104b4),
src/reviewbench/metrics.py: same counting rules, trimmed to what this harness reports,
plus a per-dataset breakdown and Wilson intervals on precision and recall.

Counting rules:
* Only cases with status ``ok`` are scored; errors are counted separately and never
  treated as "found nothing".
* TP: a finding matched to an issue. FN: an issue with no matched finding. FP: a finding
  with no matched issue (including duplicates of an already-matched issue).
* Per category, TP and FN go to the ground-truth issue's category; FP to the finding's.
* A ratio with a zero denominator is ``None`` ("n/a"), not 0 and not 1.
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Iterable

from pydantic import BaseModel

from review_eval.models import Case, CaseResult


class PRF(BaseModel):
    tp: int = 0
    fp: int = 0
    fn: int = 0
    precision: float | None = None
    recall: float | None = None
    f1: float | None = None
    precision_ci: tuple[float, float] | None = None
    recall_ci: tuple[float, float] | None = None


class Metrics(BaseModel):
    total_cases: int
    scored_cases: int
    error_cases: int
    overall: PRF
    per_dataset: dict[str, PRF]
    per_category: dict[str, PRF]
    clean_cases: int
    clean_cases_flagged: int
    findings_on_clean_cases: int


def safe_div(num: float, den: float) -> float | None:
    return None if den == 0 else num / den


def wilson_interval(successes: int, n: int, z: float = 1.96) -> tuple[float, float] | None:
    """95% Wilson score interval for a proportion; behaves well at small counts."""
    if n == 0:
        return None
    p = successes / n
    denom = 1 + z**2 / n
    centre = (p + z**2 / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z**2 / (4 * n**2)) / denom
    return max(0.0, centre - half), min(1.0, centre + half)


def prf(tp: int, fp: int, fn: int) -> PRF:
    precision = safe_div(tp, tp + fp)
    recall = safe_div(tp, tp + fn)
    f1 = None
    if precision is not None and recall is not None:
        f1 = 0.0 if precision + recall == 0 else 2 * precision * recall / (precision + recall)
    return PRF(
        tp=tp,
        fp=fp,
        fn=fn,
        precision=precision,
        recall=recall,
        f1=f1,
        precision_ci=wilson_interval(tp, tp + fp),
        recall_ci=wilson_interval(tp, tp + fn),
    )


def _count(pairs: Iterable[tuple[Case, CaseResult]], location: bool = False) -> tuple[PRF, dict[str, PRF]]:
    tp = fp = fn = 0
    by_cat: dict[str, Counter[str]] = {}
    for case, result in pairs:
        chosen = result.location_matches if location else result.matches
        matched_findings = {m.finding_index for m in chosen}
        matched_issues = {m.issue_index for m in chosen}
        for idx, issue in enumerate(case.expected_issues):
            key = "tp" if idx in matched_issues else "fn"
            by_cat.setdefault(issue.category.value, Counter())[key] += 1
        for idx, finding in enumerate(result.findings):
            if idx not in matched_findings:
                by_cat.setdefault(finding.category.value, Counter())["fp"] += 1
        tp += len(matched_issues)
        fn += len(case.expected_issues) - len(matched_issues)
        fp += len(result.findings) - len(matched_findings)
    per_category = {cat: prf(c["tp"], c["fp"], c["fn"]) for cat, c in sorted(by_cat.items())}
    return prf(tp, fp, fn), per_category


def compute_metrics(cases: list[Case], results: list[CaseResult], location: bool = False) -> Metrics:
    """Strict-rule metrics, or with location=True the old location-only rule."""
    by_id = {c.id: c for c in cases}
    pairs = [(by_id[r.case_id], r) for r in results]
    scored = [(c, r) for c, r in pairs if r.status == "ok"]
    overall, per_category = _count(scored, location)
    per_dataset: dict[str, PRF] = {
        str(ds): _count([(c, r) for c, r in scored if c.dataset == ds], location)[0]
        for ds in sorted({c.dataset for c, _ in scored})
    }
    clean = [(c, r) for c, r in scored if c.is_clean]
    return Metrics(
        total_cases=len(pairs),
        scored_cases=len(scored),
        error_cases=len(pairs) - len(scored),
        overall=overall,
        per_dataset=per_dataset,
        per_category=per_category,
        clean_cases=len(clean),
        clean_cases_flagged=sum(1 for _, r in clean if r.findings),
        findings_on_clean_cases=sum(len(r.findings) for _, r in clean),
    )


def cohen_kappa(pairs: list[tuple[bool, bool]]) -> float | None:
    """Cohen's kappa for two raters' yes/no calls on the same items; None if undefined."""
    n = len(pairs)
    if n == 0:
        return None
    observed = sum(a == b for a, b in pairs) / n
    pa = sum(a for a, _ in pairs) / n
    pb = sum(b for _, b in pairs) / n
    expected = pa * pb + (1 - pa) * (1 - pb)
    if expected == 1:
        return None  # both raters gave one answer to everything: agreement can't be told from chance
    return (observed - expected) / (1 - expected)
