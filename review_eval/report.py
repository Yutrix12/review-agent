"""Write report.md and dashboard.html from a scored run."""

from __future__ import annotations

import html
from collections import Counter
from typing import Any

from pydantic import BaseModel

from review_eval.fixcheck import FixSummary
from review_eval.metrics import PRF, Metrics, cohen_kappa
from review_eval.models import Case, CaseResult, LLMCall, MatchEvidence
from review_eval.pipeline import SYSTEM_LABELS, SYSTEM_STAGES


class SystemCost(BaseModel):
    llm_calls: int = 0
    cached_calls: int = 0
    failed_calls: int = 0
    prompt_tokens: int = 0
    output_tokens: int = 0
    llm_seconds: float = 0.0
    linter_seconds: float = 0.0
    cost_usd: float = 0.0

    @property
    def total_seconds(self) -> float:
        return self.llm_seconds + self.linter_seconds


class ReportData(BaseModel):
    meta: dict[str, Any]
    systems: list[str]
    metrics: dict[str, Metrics]
    costs: dict[str, SystemCost]
    fixcheck: dict[str, FixSummary]
    verifier: dict[str, Any]
    missed: dict[str, list[dict[str, str]]]
    adjusted_precision: dict[str, dict[str, Any]] = {}
    location_metrics: dict[str, Metrics] = {}
    evidence: dict[str, Any] = {}
    judge_agreement: dict[str, Any] = {}


def system_costs(
    systems: list[str], calls: list[LLMCall], linter_seconds: float, price_in: float, price_out: float
) -> dict[str, SystemCost]:
    out: dict[str, SystemCost] = {}
    for name in systems:
        stages = SYSTEM_STAGES[name]
        mine = [c for c in calls if c.stage in stages]
        cost = SystemCost(
            llm_calls=len(mine),
            cached_calls=sum(c.cached for c in mine),
            failed_calls=sum(not c.ok for c in mine),
            prompt_tokens=sum(c.prompt_tokens for c in mine),
            output_tokens=sum(c.output_tokens for c in mine),
            llm_seconds=sum(c.duration_s for c in mine),
            linter_seconds=linter_seconds if name in ("linters", "pipeline") else 0.0,
        )
        cost.cost_usd = (cost.prompt_tokens * price_in + cost.output_tokens * price_out) / 1_000_000
        out[name] = cost
    return out


def verifier_stats(cases: list[Case], reviewer: list[CaseResult], verified: list[CaseResult]) -> dict[str, Any]:
    """How many reviewer findings the verifier dropped, why, and how many true positives it lost."""
    reasons: Counter[str] = Counter()
    total = kept = 0
    for r in reviewer:
        for f in r.findings:
            total += 1
            if f.verification and f.verification.kept:
                kept += 1
            else:
                reasons[(f.verification.drop_reason if f.verification else None) or "not verified"] += 1
    tp_before = sum(len(r.matches) for r in reviewer)
    tp_after = sum(len(r.matches) for r in verified)
    return {"findings": total, "kept": kept, "dropped": total - kept, "drop_reasons": dict(reasons.most_common()),
            "tp_before": tp_before, "tp_after": tp_after}


def missed_bugs(cases: list[Case], results: list[CaseResult]) -> list[dict[str, str]]:
    by_id = {c.id: c for c in cases}
    out = []
    for r in results:
        case = by_id[r.case_id]
        matched = {m.issue_index for m in r.matches}
        for i, issue in enumerate(case.expected_issues):
            if i not in matched:
                out.append({"case": case.id, "dataset": case.dataset, "file": issue.file,
                            "lines": f"{issue.line_start}-{issue.line_end}", "category": issue.category.value,
                            "description": issue.description,
                            "status": "error" if r.status != "ok" else "missed"})
    return out


def _unique_candidates(scored: dict[str, list[CaseResult]]) -> dict[tuple[Any, ...], dict[str, Any]]:
    """Every finding/bug pair that was near enough to be considered, once, across systems."""
    out: dict[tuple[Any, ...], dict[str, Any]] = {}
    for results in scored.values():
        for r in results:
            for c in r.candidates:
                f = r.findings[c.finding_index]
                key = (r.case_id, c.issue_index, f.file, f.line_start, f.line_end, " ".join(f.explanation.split()))
                if key not in out and c.evidence is not None:
                    out[key] = {"case": r.case_id, "lines": f"{f.line_start}-{f.line_end}",
                                "by": f.source, "explanation": f.explanation, "evidence": c.evidence}
    return out


def match_evidence_summary(scored: dict[str, list[CaseResult]]) -> dict[str, Any]:
    """Per system: what established each strict match, and what the location rule credited
    that the strict rule did not. Plus the list of distinct near pairs and their verdicts."""
    per_system: dict[str, dict[str, int]] = {}
    for name, results in scored.items():
        by_source: Counter[str] = Counter()
        rejected = unresolved = 0
        for r in results:
            strict = {(m.finding_index, m.issue_index) for m in r.matches}
            for m in r.matches:
                by_source[m.evidence.source if m.evidence else "none"] += 1
            ev = {(c.finding_index, c.issue_index): c.evidence for c in r.candidates}
            for m in r.location_matches:
                if (m.finding_index, m.issue_index) in strict:
                    continue
                e = ev.get((m.finding_index, m.issue_index))
                if e is None or e.verdict == "unknown":
                    unresolved += 1
                else:
                    rejected += 1
        per_system[name] = {"label": by_source["label"], "test": by_source["test"], "judge": by_source["judge"],
                            "location_rejected": rejected, "location_unresolved": unresolved}
    pairs = sorted(_unique_candidates(scored).values(), key=lambda x: (x["case"], x["lines"]))
    rows = []
    for p in pairs:
        pe: MatchEvidence = p["evidence"]
        rows.append({"case": p["case"], "lines": p["lines"], "by": p["by"], "explanation": p["explanation"],
                     "verdict": pe.verdict, "decided_by": pe.source, "reason": pe.reason,
                     "judge_verdict": pe.judge_verdict, "judge_reason": pe.judge_reason,
                     "test_fixed": pe.test_fixed})
    return {"per_system": per_system, "pairs": rows}


def judge_agreement(scored: dict[str, list[CaseResult]]) -> dict[str, Any]:
    """How well the judge, and the single-fix test, agree with the stored labels."""
    evs: list[MatchEvidence] = [p["evidence"] for p in _unique_candidates(scored).values()]
    labelled = [e for e in evs if e.source == "label"]
    judged = [e for e in labelled if e.judge_verdict not in (None, "unknown")]
    confusion: Counter[str] = Counter(f"{e.verdict}|{e.judge_verdict}" for e in judged)
    binary = [(e.verdict == "same", e.judge_verdict == "same") for e in judged]
    tested = [e for e in labelled if e.test_fixed]
    return {
        "pairs": len(evs),
        "labelled": len(labelled),
        "judged_and_labelled": len(judged),
        "agree_same_vs_not": sum(a == b for a, b in binary),
        "kappa": cohen_kappa(binary),
        "confusion": dict(confusion),
        "test_fixed": len(tested),
        "test_fixed_label_same": sum(1 for e in tested if e.verdict == "same"),
        "unlabelled_decided_by_judge": sum(1 for e in evs if e.source == "judge"),
    }



def pct(x: float | None) -> str:
    return "n/a" if x is None else f"{100 * x:.0f}%"


def ci(interval: tuple[float, float] | None) -> str:
    return "" if interval is None else f" ({100 * interval[0]:.0f}–{100 * interval[1]:.0f})"


def _prf_cells(p: PRF) -> list[str]:
    return [str(p.tp), str(p.fp), str(p.fn), pct(p.precision) + ci(p.precision_ci),
            pct(p.recall) + ci(p.recall_ci), pct(p.f1)]


def _md_table(header: list[str], rows: list[list[str]]) -> str:
    lines = ["| " + " | ".join(header) + " |", "|" + "|".join("---" for _ in header) + "|"]
    lines += ["| " + " | ".join(c.replace("|", "\\|") for c in row) + " |" for row in rows]
    return "\n".join(lines)


def _ground_truth_categories(data: ReportData) -> list[str]:
    cats: set[str] = set()
    for m in data.metrics.values():
        cats |= {c for c, p in m.per_category.items() if p.tp + p.fn > 0}
    return sorted(cats)


def accuracy_rows(data: ReportData) -> list[list[str]]:
    rows = []
    for s in data.systems:
        m = data.metrics[s]
        rows.append([SYSTEM_LABELS[s], *_prf_cells(m.overall),
                     f"{m.clean_cases_flagged}/{m.clean_cases}", str(m.error_cases)])
    return rows


ACCURACY_HEADER = ["System", "TP", "FP", "Missed", "Precision (95% CI)", "Recall (95% CI)", "F1",
                   "Clean cases flagged", "Errors"]


def strict_vs_location_rows(data: ReportData) -> list[list[str]]:
    rows = []
    for s in data.systems:
        m, lm = data.metrics[s].overall, data.location_metrics.get(s)
        e = data.evidence.get("per_system", {}).get(s, {})
        loc = lm.overall if lm else PRF()
        rows.append([SYSTEM_LABELS[s], str(m.tp), str(loc.tp), pct(m.recall), pct(loc.recall),
                     pct(m.precision), pct(loc.precision),
                     f"{e.get('label', 0)} / {e.get('test', 0)} / {e.get('judge', 0)}",
                     str(e.get("location_rejected", 0)), str(e.get("location_unresolved", 0))])
    return rows


STRICT_HEADER = ["System", "TP strict", "TP location-only", "Recall strict", "Recall location-only",
                 "Precision strict", "Precision location-only", "Strict TPs by label / test / judge",
                 "Location matches rejected", "Unresolved"]


def agreement_lines(data: ReportData) -> list[str]:
    a = data.judge_agreement
    if not a:
        return []
    kappa = "n/a" if a["kappa"] is None else f"{a['kappa']:.2f}"
    trust = ("too few labelled pairs to tell" if a["judged_and_labelled"] < 10
             else "can be used for unlabelled pairs" if a["kappa"] is not None and a["kappa"] >= 0.6
             else "NOT reliable: unlabelled pairs it decides should be labelled before quoting these numbers")
    conf = ", ".join(f"label {k.split('|')[0]} / judge {k.split('|')[1]}: {n}"
                     for k, n in sorted(a["confusion"].items())) or "none"
    return [
        f"- Distinct finding/bug pairs near a known bug: {a['pairs']}. Labelled: {a['labelled']}. "
        f"Decided by the judge alone (no label): {a['unlabelled_decided_by_judge']}.",
        f"- Judge vs labels on {a['judged_and_labelled']} labelled pairs (same vs not same): agree on "
        f"{a['agree_same_vs_not']}, Cohen's kappa {kappa}. Judge {trust}.",
        f"- Breakdown: {conf}.",
        f"- Single-fix test: {a['test_fixed']} labelled pairs had a fix that made the tests pass; "
        f"the label says \"same\" for {a['test_fixed_label_same']} of them.",
    ]


def dataset_rows(data: ReportData) -> list[list[str]]:
    rows = []
    for s in data.systems:
        for ds, p in data.metrics[s].per_dataset.items():
            rows.append([SYSTEM_LABELS[s], ds, *_prf_cells(p)])
    return rows


def category_rows(data: ReportData) -> list[list[str]]:
    rows = []
    for cat in _ground_truth_categories(data):
        row = [cat]
        for s in data.systems:
            p = data.metrics[s].per_category.get(cat, PRF())
            row.append(f"{p.tp}/{p.tp + p.fn}")
        rows.append(row)
    return rows


def fix_rows(data: ReportData) -> list[list[str]]:
    rows = []
    for s in data.systems:
        f = data.fixcheck.get(s)
        if f is None:
            rows.append([SYSTEM_LABELS[s], "no fixes suggested", "", "", "", "", ""])
            continue
        rows.append([
            SYSTEM_LABELS[s],
            f"{f.bugs_fixed}/{f.bugs_total}",
            f"{f.bugs_with_fix_applied}/{f.bugs_total}",
            f"{f.fixes_applied}/{f.fixes_suggested}",
            str(f.new_failing_tests),
            f"{f.clean_cases_broken}/{f.clean_cases} (fixes applied to {f.clean_cases_with_fixes_applied})",
            "yes" if f.all_tests_pass_after else "no",
        ])
    return rows


FIX_HEADER = ["System", "Bugs fixed (tests pass)", "Bugs with a fix applied", "Fixes applied / suggested",
              "New failing tests", "Clean programs broken by false-positive fixes", "All tests pass after"]


def cost_rows(data: ReportData) -> list[list[str]]:
    rows = []
    for s in data.systems:
        c = data.costs[s]
        rows.append([SYSTEM_LABELS[s], str(c.llm_calls), f"{c.prompt_tokens:,}", f"{c.output_tokens:,}",
                     f"{c.total_seconds / 60:.1f} min", f"${c.cost_usd:.2f}", str(c.cached_calls),
                     str(c.failed_calls)])
    return rows


COST_HEADER = ["System", "LLM calls", "Prompt tokens", "Output tokens", "Run time", "Cost",
               "Cache hits", "Failed calls"]



def render_markdown(data: ReportData) -> str:
    m = data.meta
    out = [
        "# AI code review evaluation",
        "",
        f"Run `{m['run_id']}` on {m['started']}. Split **{m['split']}**, seed {m['seed']}, model "
        f"`{m['model']}` (local, Ollama). {m['cases']} cases: {m['bugs']} known bugs and "
        f"{m['clean_cases']} clean cases ({m['dataset_summary']}).",
        "",
        "## How to read this",
        "",
        "- A finding counts as a true positive (TP) if it is in the right file, within "
        f"±{m['line_tolerance']} lines of a known bug, AND it is shown to describe that bug: a stored label says "
        "so, or its own fix alone makes the program's tests pass, or the judge model says so after comparing it "
        "with the bug's description. Each bug can be matched once.",
        "- The old location-only rule (right place and a compatible category, whatever the finding says) is "
        "shown next to it for comparison. It credits findings that point at the bug but describe something else.",
        "- Every other finding is a false positive (FP), including findings on clean cases. Some FPs may be real "
        "issues nobody labelled; they are listed in `unmatched_<system>.csv` for review.",
        "- The ranges in brackets are 95% confidence intervals. With this few bugs they are wide: treat "
        "differences smaller than the overlap as noise.",
        "- QuixBugs is widely used in research, so the model may have seen these programs. reviewbench was "
        "published after this model was released. Compare the two in the per-dataset table.",
        "",
        "## Accuracy",
        "",
        _md_table(ACCURACY_HEADER, accuracy_rows(data)),
        "",
    ]
    if data.adjusted_precision:
        out += ["### Precision after manual labelling of unmatched findings", "",
                _md_table(["System", "Labelled real", "Labelled", "Unmatched", "Adjusted precision"],
                          [[SYSTEM_LABELS[s], str(v["real"]), str(v["labelled"]), str(v["unmatched"]),
                            pct(v["precision"])] for s, v in data.adjusted_precision.items()]), ""]
    if data.location_metrics:
        out += ["## Strict vs location-only scoring", "",
                _md_table(STRICT_HEADER, strict_vs_location_rows(data)), ""]
    sc = m.get("scoring") or {}
    judge = sc.get("judge")
    out += ["## How far the scoring can be trusted", "",
            f"- Labels on file: {sc.get('labels', 0)}. Judge: "
            + (f"`{judge['model']}`, prompt {judge['prompt_sha256'][:12]}." if judge else "none.")]
    out += agreement_lines(data) + [""]
    pairs = data.evidence.get("pairs", [])
    if pairs:
        out += ["<details><summary>Every finding/bug pair near a known bug, with its verdict "
                f"({len(pairs)})</summary>", "",
                _md_table(["Case", "Lines", "Finding by", "Verdict", "Decided by", "Judge", "Fix passes tests",
                           "Why", "Finding"],
                          [[p["case"], p["lines"], p["by"], p["verdict"], p["decided_by"],
                            str(p["judge_verdict"]), {True: "yes", False: "no", None: "-"}[p["test_fixed"]],
                            p["reason"], p["explanation"][:160]] for p in pairs]),
                "", "</details>", ""]
    out += [
        "## By dataset", "",
        _md_table(["System", "Dataset", "TP", "FP", "Missed", "Precision (95% CI)", "Recall (95% CI)", "F1"],
                  dataset_rows(data)),
        "",
        "## Bugs found, by category", "",
        "Found / total known bugs in each category.", "",
        _md_table(["Category", *[SYSTEM_LABELS[s] for s in data.systems]], category_rows(data)),
        "",
        "## Fix safety (QuixBugs only)", "",
        "Each system's suggested fixes are applied to a copy of the program and its tests are run. reviewbench "
        "cases have no tests, so they are not checked.", "",
        _md_table(FIX_HEADER, fix_rows(data)),
        "",
    ]
    v = data.verifier
    if v:
        reasons = "; ".join(f"{k}: {n}" for k, n in v["drop_reasons"].items()) or "none"
        out += [
            "## What the verifier did", "",
            f"- Reviewer findings: {v['findings']}. Kept: {v['kept']}. Dropped: {v['dropped']} ({reasons}).",
            f"- True positives before the verifier: {v['tp_before']}; after: {v['tp_after']} "
            f"(lost {v['tp_before'] - v['tp_after']}).", "",
        ]
    out += [
        "## Run time, tokens and cost", "",
        "Run time is the sum of LLM call times plus linter time; for cached calls it is the time of the "
        "original call. Cost is $0 because the model runs locally.", "",
        _md_table(COST_HEADER, cost_rows(data)),
        "",
    ]
    for s in ("pipeline", "llm_plain"):
        if s in data.missed:
            missed = data.missed[s]
            out += [f"## Bugs missed by: {SYSTEM_LABELS[s]} ({len(missed)})", ""]
            out += [_md_table(["Case", "Lines", "Category", "Bug"],
                              [[x["case"] + (" (error)" if x["status"] == "error" else ""), x["lines"],
                                x["category"], x["description"]] for x in missed]) if missed else "None.", ""]
    out += [
        "## Reproducibility", "",
        "- Prompts (sha256): " + ", ".join(f"`{k}` {h[:12]}" for k, h in m["prompt_sha256"].items()),
        f"- Earlier runs on the test split before this one: {m['previous_test_runs']}.",
        f"- LLM settings: {m['llm_settings']}",
        f"- Datasets: {m['dataset_sources']}",
        "",
    ]
    return "\n".join(out)



_CSS = """
.viz-root{color-scheme:light;--surface-1:#ffffff;--surface-2:#f6f6f6;--text-primary:#191919;
--text-secondary:#666666;--grid:#e3e3e3;--series-1:#257de0;--good:#006c10;--critical:#c42f30;
font:14px/1.45 system-ui,-apple-system,"Segoe UI",sans-serif;background:var(--surface-1);
color:var(--text-primary);max-width:1180px;margin:0 auto;padding:24px}
@media (prefers-color-scheme:dark){:root:where(:not([data-theme="light"])) .viz-root{color-scheme:dark;
--surface-1:#191919;--surface-2:#222222;--text-primary:#efefef;--text-secondary:#9c9c9c;--grid:#383838;
--series-1:#338ced;--good:#0aac23;--critical:#eb6263}}
body{margin:0;background:var(--surface-1)}
h1{font-size:22px;margin:0 0 4px}h2{font-size:17px;margin:32px 0 8px}
.sub{color:var(--text-secondary);margin:0 0 16px}
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:12px;margin:16px 0}
.tile{background:var(--surface-2);border-radius:8px;padding:12px 14px}
.tile .k{color:var(--text-secondary);font-size:12px}.tile .v{font-size:26px;font-weight:600}
.tile .d{color:var(--text-secondary);font-size:12px}
table{border-collapse:collapse;width:100%;margin:8px 0;font-variant-numeric:tabular-nums}
th,td{text-align:left;padding:6px 8px;border-bottom:1px solid var(--grid);vertical-align:top}
th{color:var(--text-secondary);font-weight:600;font-size:12px}
.charts{display:grid;grid-template-columns:repeat(auto-fit,minmax(520px,1fr));gap:16px}
.chart{background:var(--surface-2);border-radius:8px;padding:12px}
.chart h3{font-size:14px;margin:0 0 4px}.chart p{margin:0 0 6px;color:var(--text-secondary);font-size:12px}
svg text{fill:var(--text-primary);font-size:12px}svg .muted{fill:var(--text-secondary)}
svg .grid{stroke:var(--grid);stroke-width:1}svg .ci{stroke:var(--series-1);stroke-width:2;stroke-linecap:round}
svg .dot{fill:var(--series-1);stroke:var(--surface-2);stroke-width:2}
svg .hit{fill:transparent}svg g.row:hover .dot{r:7}
.note{color:var(--text-secondary);font-size:12px}
details{margin:8px 0}summary{cursor:pointer;color:var(--text-secondary)}
"""


def _esc(x: object) -> str:
    return html.escape(str(x))


def _html_table(header: list[str], rows: list[list[str]]) -> str:
    head = "".join(f"<th>{_esc(h)}</th>" for h in header)
    body = "".join("<tr>" + "".join(f"<td>{_esc(c)}</td>" for c in row) + "</tr>" for row in rows)
    return f"<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>"


def _ci_chart(data: ReportData, metric: str, title: str, subtitle: str) -> str:
    """Dot + 95% CI range per system, on a shared 0-100% axis."""
    label_w, plot_w, row_h, top = 300, 300, 30, 22
    height = top + row_h * len(data.systems) + 8
    parts = [f'<svg viewBox="0 0 {label_w + plot_w + 50} {height}" width="100%" role="img" '
             f'aria-label="{_esc(title)}">']
    for t in range(0, 101, 25):
        x = label_w + plot_w * t / 100
        parts.append(f'<line class="grid" x1="{x}" y1="{top - 6}" x2="{x}" y2="{height - 6}"/>')
        parts.append(f'<text class="muted" x="{x}" y="{top - 10}" text-anchor="middle">{t}%</text>')
    for i, s in enumerate(data.systems):
        p = data.metrics[s].overall
        value = getattr(p, metric)
        interval = getattr(p, f"{metric}_ci")
        y = top + row_h * i + row_h / 2
        tip = f"{SYSTEM_LABELS[s]}: {pct(value)}{ci(interval)}; TP {p.tp}, FP {p.fp}, missed {p.fn}"
        parts.append(f'<g class="row"><title>{_esc(tip)}</title>')
        parts.append(f'<rect class="hit" x="0" y="{y - row_h / 2}" width="{label_w + plot_w + 50}" height="{row_h}"/>')
        parts.append(f'<text x="{label_w - 10}" y="{y + 4}" text-anchor="end">{_esc(SYSTEM_LABELS[s])}</text>')
        if value is None or interval is None:
            parts.append(f'<text class="muted" x="{label_w + 4}" y="{y + 4}">n/a</text></g>')
            continue
        x0, x1 = (label_w + plot_w * interval[0], label_w + plot_w * interval[1])
        xv = label_w + plot_w * value
        parts.append(f'<line class="ci" x1="{x0:.1f}" y1="{y}" x2="{x1:.1f}" y2="{y}"/>')
        parts.append(f'<circle class="dot" cx="{xv:.1f}" cy="{y}" r="5"/>')
        parts.append(f'<text x="{label_w + plot_w + 8}" y="{y + 4}">{pct(value)}</text></g>')
    parts.append("</svg>")
    return (f'<div class="chart"><h3>{_esc(title)}</h3><p>{_esc(subtitle)}</p>{"".join(parts)}</div>')


def render_html(data: ReportData) -> str:
    m = data.meta
    best = data.metrics.get("pipeline") or next(iter(data.metrics.values()))
    pipe_fix = data.fixcheck.get("pipeline")
    tiles = [
        ("Bugs found by the full pipeline", f"{best.overall.tp}/{best.overall.tp + best.overall.fn}",
         f"recall {pct(best.overall.recall)}{ci(best.overall.recall_ci)}"),
        ("Pipeline precision", pct(best.overall.precision),
         f"{best.overall.fp} false positives; {best.clean_cases_flagged}/{best.clean_cases} clean cases flagged"),
    ]
    if pipe_fix:
        tiles.append(("Bugs fixed by pipeline fixes", f"{pipe_fix.bugs_fixed}/{pipe_fix.bugs_total}",
                      f"{pipe_fix.new_failing_tests} new failing tests; "
                      f"{pipe_fix.clean_cases_broken} clean programs broken"))
    tiles.append(("Cases", str(m["cases"]), f"{m['bugs']} known bugs, {m['clean_cases']} clean"))
    tile_html = "".join(
        f'<div class="tile"><div class="k">{_esc(k)}</div><div class="v">{_esc(v)}</div>'
        f'<div class="d">{_esc(d)}</div></div>' for k, v, d in tiles
    )
    sections = [
        "<h1>AI code review evaluation</h1>",
        f'<p class="sub">Run {_esc(m["run_id"])} · split {_esc(m["split"])} · seed {_esc(m["seed"])} · '
        f'model {_esc(m["model"])} (local) · {_esc(m["dataset_summary"])}</p>',
        f'<div class="tiles">{tile_html}</div>',
        '<div class="charts">',
        _ci_chart(data, "recall", "Recall: share of known bugs found", "Dot = estimate, line = 95% CI"),
        _ci_chart(data, "precision", "Precision: share of findings that are known bugs",
                  "Dot = estimate, line = 95% CI. Unlabelled real issues count against precision."),
        "</div>",
        "<h2>Accuracy</h2>",
        '<p class="note">A finding counts only if it is near a known bug and is shown (by a label, its fix '
        "passing the tests, or the judge) to describe that bug.</p>",
        _html_table(ACCURACY_HEADER, accuracy_rows(data)),
        "<h2>Strict vs location-only scoring</h2>",
        _html_table(STRICT_HEADER, strict_vs_location_rows(data)),
        "<h2>How far the scoring can be trusted</h2>",
        "<ul>" + "".join(f"<li>{_esc(line[2:])}</li>" for line in agreement_lines(data)) + "</ul>",
        "<h2>By dataset</h2>",
        _html_table(["System", "Dataset", "TP", "FP", "Missed", "Precision (95% CI)", "Recall (95% CI)", "F1"],
                    dataset_rows(data)),
        "<h2>Bugs found, by category</h2>", '<p class="note">Found / total known bugs.</p>',
        _html_table(["Category", *[SYSTEM_LABELS[s] for s in data.systems]], category_rows(data)),
        "<h2>Fix safety (QuixBugs only)</h2>",
        '<p class="note">Suggested fixes applied to a copy of each program, then its tests run.</p>',
        _html_table(FIX_HEADER, fix_rows(data)),
        "<h2>Run time, tokens and cost</h2>", _html_table(COST_HEADER, cost_rows(data)),
    ]
    v = data.verifier
    if v:
        reasons = "; ".join(f"{k}: {n}" for k, n in v["drop_reasons"].items()) or "none"
        sections += ["<h2>What the verifier did</h2>",
                     f"<p>{v['findings']} reviewer findings; {v['kept']} kept, {v['dropped']} dropped "
                     f"({_esc(reasons)}). True positives {v['tp_before']} → {v['tp_after']}.</p>"]
    for s in ("pipeline", "llm_plain"):
        if s in data.missed:
            rows = [[x["case"], x["lines"], x["category"], x["description"]] for x in data.missed[s]]
            sections += [f"<details><summary>Bugs missed by {_esc(SYSTEM_LABELS[s])} ({len(rows)})</summary>",
                         _html_table(["Case", "Lines", "Category", "Bug"], rows), "</details>"]
    sections.append('<p class="note">Prompts sha256: '
                    + ", ".join(f"{_esc(k)} {h[:12]}" for k, h in m["prompt_sha256"].items())
                    + f". Earlier test-split runs: {m['previous_test_runs']}.</p>")
    body = "\n".join(sections)
    return (f'<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width,initial-scale=1">'
            f"<title>AI code review evaluation · {_esc(m['run_id'])}</title><style>{_CSS}</style></head>"
            f'<body><main class="viz-root">{body}</main></body></html>')
