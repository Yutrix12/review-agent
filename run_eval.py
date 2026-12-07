"""Run the whole evaluation with one command.

    python run_eval.py --seed 42                 # test split (the reported numbers)
    python run_eval.py --split dev --seed 7      # dev split, for prompt work
    python run_eval.py --skip-llm                # linters only, no Ollama needed
    python run_eval.py --rescore runs/<run_id>   # re-score after labelling unmatched findings

Outputs go to runs/<timestamp>_<split>_seed<seed>/. See README.md for how to read them.
"""

from __future__ import annotations

import argparse
import csv
import json
import platform
import time
import tomllib
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Any

from review_eval.datasets import load_cases
from review_eval.evidence import EvidenceResolver
from review_eval.fixcheck import FixSummary, TestRunner, baseline_outcomes, check_system
from review_eval.labels import load_labels
from review_eval.linters import run_linters
from review_eval.llm import LLMSettings, OllamaClient
from review_eval.metrics import Metrics, compute_metrics, prf
from review_eval.models import Case, CaseResult, Finding, LLMCall
from review_eval.pipeline import ALL_SYSTEMS, RawResults, run_llm_stages, score
from review_eval.prompts import load_prompt
from review_eval.report import (
    ReportData,
    judge_agreement,
    match_evidence_summary,
    missed_bugs,
    render_html,
    render_markdown,
    system_costs,
    verifier_stats,
)

ROOT = Path(__file__).resolve().parent
RUNS = ROOT / "runs"
CACHE = ROOT / ".cache" / "llm"
PROMPT_NAMES = ("reviewer", "baseline_plain", "verifier")
JUDGE_PROMPT = "judge"
FIX_SYSTEMS = ("llm_plain", "llm_reviewer", "llm_verified", "pipeline")
CSV_FIELDS = ["case_id", "dataset", "case_kind", "file", "line_start", "line_end", "category", "severity",
              "source", "confidence", "explanation", "label"]


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--seed", type=int, default=42, help="LLM sampling seed (does not change the split)")
    p.add_argument("--split", choices=["test", "dev", "all"], default="test")
    p.add_argument("--model", help="override the Ollama model from config/eval.toml")
    p.add_argument("--limit", type=int, help="only the first N cases (smoke test)")
    p.add_argument("--skip-llm", action="store_true", help="run the linters only")
    p.add_argument("--no-cache", action="store_true", help="ignore cached LLM responses")
    p.add_argument("--skip-fixcheck", action="store_true", help="do not apply fixes or run tests")
    p.add_argument("--rescore", type=Path, help="re-score an existing run directory")
    p.add_argument("--config", type=Path, default=ROOT / "config" / "eval.toml")
    return p.parse_args()


def log(msg: str) -> None:
    print(msg, flush=True)



def save_unmatched(run_dir: Path, cases: list[Case], scored: dict[str, list[CaseResult]]) -> None:
    by_id = {c.id: c for c in cases}
    for system, results in scored.items():
        with (run_dir / f"unmatched_{system}.csv").open("w", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=CSV_FIELDS)
            writer.writeheader()
            for r in results:
                matched = {m.finding_index for m in r.matches}
                case = by_id[r.case_id]
                for i, f in enumerate(r.findings):
                    if i in matched:
                        continue
                    writer.writerow({
                        "case_id": r.case_id, "dataset": case.dataset,
                        "case_kind": "clean" if case.is_clean else "has_bugs",
                        "file": f.file, "line_start": f.line_start, "line_end": f.line_end,
                        "category": f.category.value, "severity": f.severity.value, "source": f.source,
                        "confidence": f"{f.confidence:.2f}", "explanation": f.explanation, "label": "",
                    })


def _has_manual_labels(run_dir: Path) -> bool:
    for path in run_dir.glob("unmatched_*.csv"):
        with path.open(encoding="utf-8") as fh:
            if any(r.get("label", "").strip() for r in csv.DictReader(fh)):
                return True
    return False


def build_resolver(
    cfg: dict[str, Any], run_dir: Path, use_judge: bool = True
) -> tuple[EvidenceResolver, dict[str, Any]]:
    """Evidence for strict matching: stored labels, single-fix tests and the judge model."""
    labels = load_labels()
    fx = cfg["fixcheck"]
    runner = TestRunner(run_dir / "work" / "pair_tests", fx["per_test_timeout_s"], fx["per_program_timeout_s"])
    resolver = EvidenceResolver(labels=labels, runner=runner)
    jcfg = dict(cfg.get("judge", {}))
    info: dict[str, Any] = {"labels": len(labels), "judge": None}
    if use_judge and jcfg.pop("enabled", False):
        settings = LLMSettings(host=cfg["llm"]["host"], think=None, **jcfg)
        client = OllamaClient(settings, cache_dir=CACHE, log_path=run_dir / "llm_calls.jsonl")
        client.check_ready()
        prompt = load_prompt(JUDGE_PROMPT)
        resolver.judge_client, resolver.judge_prompt = client, prompt
        info["judge"] = {"model": settings.model, "prompt_sha256": prompt.sha256}
    else:
        log("  No judge: pairs without a label or a passing fix stay unresolved and don't count as found.")
    return resolver, info


def adjusted_precision(run_dir: Path, metrics: dict[str, Metrics]) -> dict[str, dict[str, Any]]:
    """Use the `label` column (real / noise) of unmatched_<system>.csv, if anyone filled it in."""
    out: dict[str, dict[str, Any]] = {}
    for system, m in metrics.items():
        path = run_dir / f"unmatched_{system}.csv"
        if not path.exists():
            continue
        with path.open(encoding="utf-8") as fh:
            rows = list(csv.DictReader(fh))
        labelled = [r for r in rows if r.get("label", "").strip()]
        if not labelled:
            continue
        real = sum(1 for r in labelled if r["label"].strip().lower() == "real")
        tp, fp = m.overall.tp, m.overall.fp
        out[system] = {"real": real, "labelled": len(labelled), "unmatched": len(rows),
                       "precision": prf(tp + real, fp - real, 0).precision}
    return out


def load_calls(path: Path) -> list[LLMCall]:
    if not path.exists():
        return []
    return [LLMCall.model_validate_json(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def write_reports(run_dir: Path, cases: list[Case], raw: RawResults, meta: dict[str, Any],
                  fixcheck: dict[str, FixSummary], line_tolerance: int, price_in: float, price_out: float,
                  resolver: EvidenceResolver) -> None:
    log("Scoring: checking that findings near each known bug describe it")
    scored = score(cases, raw, line_tolerance, resolver)
    metrics = {s: compute_metrics(cases, r) for s, r in scored.items()}
    location_metrics = {s: compute_metrics(cases, r, location=True) for s, r in scored.items()}
    (run_dir / "findings").mkdir(exist_ok=True)
    for system, results in scored.items():
        (run_dir / "findings" / f"{system}.json").write_text(
            json.dumps([r.model_dump(mode="json") for r in results], indent=1), encoding="utf-8")
    if not _has_manual_labels(run_dir):
        save_unmatched(run_dir, cases, scored)
    systems = [s for s in ALL_SYSTEMS if s in scored]
    calls = load_calls(run_dir / "llm_calls.jsonl")
    data = ReportData(
        meta=meta,
        systems=systems,
        metrics=metrics,
        costs=system_costs(systems, calls, raw.linter_seconds, price_in, price_out),
        fixcheck=fixcheck,
        verifier=verifier_stats(cases, scored["llm_reviewer"], scored["llm_verified"])
        if "llm_reviewer" in scored else {},
        missed={s: missed_bugs(cases, scored[s]) for s in ("pipeline", "llm_plain", "linters") if s in scored},
        adjusted_precision=adjusted_precision(run_dir, metrics),
        location_metrics=location_metrics,
        evidence=match_evidence_summary(scored),
        judge_agreement=judge_agreement(scored),
    )
    (run_dir / "scores.json").write_text(
        json.dumps({"strict": {s: m.model_dump(mode="json") for s, m in metrics.items()},
                    "location_only": {s: m.model_dump(mode="json") for s, m in location_metrics.items()}},
                   indent=1), encoding="utf-8")
    (run_dir / "report.md").write_text(render_markdown(data), encoding="utf-8")
    (run_dir / "dashboard.html").write_text(render_html(data), encoding="utf-8")


def save_results(run_dir: Path, cases: list[Case], raw: RawResults, meta: dict[str, Any],
                 fixcheck: dict[str, FixSummary]) -> None:
    payload = {
        "meta": meta,
        "case_ids": [c.id for c in cases],
        "linter_seconds": raw.linter_seconds,
        "errors": raw.errors,
        "raw_findings": {s: {cid: [f.model_dump(mode="json") for f in fs] for cid, fs in by_case.items()}
                         for s, by_case in raw.findings.items()},
        "fixcheck": {s: f.model_dump(mode="json") for s, f in fixcheck.items()},
    }
    (run_dir / "results.json").write_text(json.dumps(payload, indent=1), encoding="utf-8")


def rescore(run_dir: Path, cfg: dict[str, Any]) -> None:
    payload = json.loads((run_dir / "results.json").read_text(encoding="utf-8"))
    meta = payload["meta"]
    wanted = set(payload["case_ids"])
    cases = [c for c in load_cases(meta["split"]) if c.id in wanted]
    raw = RawResults(
        findings={s: {cid: [Finding.model_validate(f) for f in fs] for cid, fs in by_case.items()}
                  for s, by_case in payload["raw_findings"].items()},
        errors=payload["errors"],
        linter_seconds=payload["linter_seconds"],
    )
    fixcheck = {s: FixSummary.model_validate(f) for s, f in payload["fixcheck"].items()}
    resolver, meta["scoring"] = build_resolver(cfg, run_dir)
    write_reports(run_dir, cases, raw, meta, fixcheck, cfg["scoring"]["line_tolerance"],
                  cfg["cost"]["input_usd_per_mtok"], cfg["cost"]["output_usd_per_mtok"], resolver)
    log(f"Re-scored {run_dir}. See report.md and dashboard.html.")



def main() -> None:
    args = parse_args()
    cfg = tomllib.loads(args.config.read_text(encoding="utf-8"))
    if args.rescore:
        rescore(args.rescore, cfg)
        return

    llm_cfg = dict(cfg["llm"])
    if args.model:
        llm_cfg["model"] = args.model
    settings = LLMSettings(**llm_cfg, seed=args.seed)
    tol = cfg["scoring"]["line_tolerance"]

    started = datetime.now()
    run_id = f"{started:%Y%m%d-%H%M%S}_{args.split}_seed{args.seed}"
    run_dir = RUNS / run_id
    run_dir.mkdir(parents=True)
    previous_test_runs = sum(1 for d in RUNS.glob("*_test_*") if d != run_dir and (d / "results.json").exists())

    cases = load_cases(args.split)
    if args.limit:
        cases = cases[: args.limit]
    prompts = {name: load_prompt(name) for name in PROMPT_NAMES}
    meta: dict[str, Any] = {
        "run_id": run_id,
        "started": f"{started:%Y-%m-%d %H:%M}",
        "split": args.split,
        "seed": args.seed,
        "model": settings.model,
        "llm_settings": {k: v for k, v in asdict(settings).items() if k != "host"},
        "cases": len(cases),
        "bugs": sum(len(c.expected_issues) for c in cases),
        "clean_cases": sum(c.is_clean for c in cases),
        "dataset_summary": ", ".join(
            f"{ds}: {sum(1 for c in cases if c.dataset == ds)} cases" for ds in ("quixbugs", "reviewbench")),
        "line_tolerance": tol,
        "prompt_sha256": {name: p.sha256 for name, p in prompts.items()},
        "previous_test_runs": previous_test_runs,
        "dataset_sources": "QuixBugs (github.com/jkoppel/QuixBugs @ 4257f44), "
                           "reviewbench (github.com/KyleSau/reviewbench @ 71104b4)",
        "python": platform.python_version(),
    }
    log(f"Run {run_id}: {meta['cases']} cases, {meta['bugs']} known bugs, {meta['clean_cases']} clean")
    if args.split == "test":
        log(f"  Test split. Earlier test runs: {previous_test_runs}. Don't tune prompts on these results.")

    raw = RawResults()
    log("Stage 1: linters")
    t0 = time.perf_counter()
    raw.findings["linters"] = run_linters(cases, run_dir / "work" / "lint")
    raw.linter_seconds = time.perf_counter() - t0
    log(f"  {sum(len(v) for v in raw.findings['linters'].values())} findings in {raw.linter_seconds:.0f}s")

    if not args.skip_llm:
        client = OllamaClient(settings, cache_dir=CACHE, log_path=run_dir / "llm_calls.jsonl",
                              use_cache=not args.no_cache)
        client.check_ready()
        log(f"Stages 2-3: LLM reviewer, verifier and plain baseline ({settings.model})")
        run_llm_stages(cases, client, prompts, cfg["scoring"]["evidence_window"], raw, log)

    fixcheck: dict[str, FixSummary] = {}
    scored = score(cases, raw, tol)  # only the findings are needed here, not the matches
    if not args.skip_fixcheck and any(s in scored for s in FIX_SYSTEMS):
        log("Fix safety check: applying suggested fixes and running tests")
        fx = cfg["fixcheck"]
        runner = TestRunner(run_dir / "work" / "fixcheck", fx["per_test_timeout_s"], fx["per_program_timeout_s"])
        base = baseline_outcomes(cases, runner)
        for system in FIX_SYSTEMS:
            if system in scored:
                by_case = {r.case_id: r.findings for r in scored[system]}
                fixcheck[system] = check_system(system, cases, by_case, runner, base)
                f = fixcheck[system]
                log(f"  {system}: fixed {f.bugs_fixed}/{f.bugs_total}, new failing tests {f.new_failing_tests}, "
                    f"clean programs broken {f.clean_cases_broken}/{f.clean_cases}")

    resolver, meta["scoring"] = build_resolver(cfg, run_dir, use_judge=not args.skip_llm)
    save_results(run_dir, cases, raw, meta, fixcheck)
    write_reports(run_dir, cases, raw, meta, fixcheck, tol,
                  cfg["cost"]["input_usd_per_mtok"], cfg["cost"]["output_usd_per_mtok"], resolver)
    log(f"Done in {(datetime.now() - started).total_seconds() / 60:.1f} min. Report: {run_dir / 'report.md'}")
    log(f"Dashboard: {run_dir / 'dashboard.html'}")


if __name__ == "__main__":
    main()
