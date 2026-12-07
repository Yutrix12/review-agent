"""Stage 1: deterministic tools (ruff, mypy, bandit) turned into Findings.

Each case's files are written to their own folder. ruff and bandit run once over all of
them; mypy runs per case (module names repeat across cases). Only files whose full text
is known can be linted, so reviewbench changes to existing files get no linter findings.

Rule sets are chosen for bug finding, not style: ruff F (pyflakes), B (bugbear), PLE/PLW
(pylint errors and warnings), PERF; mypy with --check-untyped-defs; bandit defaults minus
B101 (assert). A finding only counts if it lands on a line the change adds.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from review_eval.diff import normalize_path, parse_diff
from review_eval.models import Case, Category, Finding, Severity

RUFF_SELECT = "F,B,PLE,PLW,PERF"
BIN = Path(sys.executable).parent

C = Category

BANDIT_CATEGORIES: dict[str, Category] = {
    "B608": C.SQL_INJECTION,
    "B105": C.HARDCODED_SECRET,
    "B106": C.HARDCODED_SECRET,
    "B107": C.HARDCODED_SECRET,
    "B301": C.INSECURE_DESERIALIZATION,
    "B302": C.INSECURE_DESERIALIZATION,
    "B403": C.INSECURE_DESERIALIZATION,
    "B506": C.INSECURE_DESERIALIZATION,
    "B110": C.SWALLOWED_EXCEPTION,
    "B112": C.SWALLOWED_EXCEPTION,
}
COMMAND_INJECTION_RULES = {"B602", "B603", "B604", "B605", "B606", "B607", "B609"}

RUFF_CATEGORIES: dict[str, Category] = {
    "SIM115": C.RESOURCE_LEAK,
    "B904": C.ERROR_HANDLING,
    "B902": C.ERROR_HANDLING,
    "PLW0718": C.SWALLOWED_EXCEPTION,
    "B006": C.LOGIC_ERROR,
    "B008": C.LOGIC_ERROR,
    "B023": C.LOGIC_ERROR,
    "F821": C.LOGIC_ERROR,
    "F811": C.LOGIC_ERROR,
    "PLE": C.LOGIC_ERROR,
    "PERF": C.PERFORMANCE,
}

MYPY_LOGIC_CODES = {"arg-type", "return-value", "operator", "index", "call-arg", "attr-defined", "misc"}
# Requests for type annotations, not defects; untyped code produces them everywhere.
MYPY_IGNORED_CODES = {"var-annotated", "annotation-unchecked", "import-untyped", "import-not-found"}


def _ruff_category(code: str) -> Category:
    for prefix in (code, code[:4], code[:3]):
        if prefix in RUFF_CATEGORIES:
            return RUFF_CATEGORIES[prefix]
    return C.OTHER


def _bandit_category(test_id: str) -> Category:
    if test_id in COMMAND_INJECTION_RULES:
        return C.COMMAND_INJECTION
    return BANDIT_CATEGORIES.get(test_id, C.SECURITY_OTHER)


def _mypy_category(code: str | None, message: str) -> Category:
    if code == "union-attr" or '"None"' in message or "Optional" in message:
        return C.NULL_HANDLING
    if code in MYPY_LOGIC_CODES:
        return C.LOGIC_ERROR
    return C.OTHER


def reviewable_lines(case: Case) -> dict[str, set[int]]:
    """Per file, the line numbers the change adds (the only lines a finding may land on)."""
    return {
        normalize_path(f.path): set(f.added_lines())
        for f in parse_diff(case.diff)
        if not f.is_deleted
    }


def _write_cases(cases: list[Case], workdir: Path) -> None:
    if workdir.exists():
        shutil.rmtree(workdir)
    for case in cases:
        for path, text in case.files.items():
            target = workdir / case.id / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")


def _split_path(workdir: Path, filename: str) -> tuple[str, str] | None:
    try:
        rel = Path(filename).resolve().relative_to(workdir.resolve())
    except ValueError:
        return None
    parts = rel.parts
    return parts[0], "/".join(parts[1:])


def _run(cmd: list[str], cwd: Path | None = None) -> str:
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", cwd=cwd, check=False)
    return proc.stdout


def _ruff(workdir: Path) -> list[tuple[str, Finding]]:
    out = _run(
        [str(BIN / "ruff"), "check", str(workdir), "--isolated", "--no-cache", "--select", RUFF_SELECT,
         "--output-format", "json", "--exit-zero"]
    )
    found: list[tuple[str, Finding]] = []
    for item in json.loads(out or "[]"):
        loc = _split_path(workdir, item["filename"])
        if loc is None:
            continue
        case_id, path = loc
        found.append((case_id, Finding(
            file=path,
            line_start=item["location"]["row"],
            line_end=item["end_location"]["row"],
            category=_ruff_category(item["code"] or ""),
            severity=Severity.MEDIUM if item["code"] and item["code"][0] in "BFP" else Severity.LOW,
            explanation=f"{item['code']}: {item['message']}",
            confidence=0.6,
            source="ruff",
            rule=item["code"],
        )))
    return found


def _bandit(workdir: Path) -> list[tuple[str, Finding]]:
    out = _run([str(BIN / "bandit"), "-q", "-r", str(workdir), "-f", "json", "--skip", "B101"])
    found: list[tuple[str, Finding]] = []
    for item in json.loads(out or '{"results": []}').get("results", []):
        loc = _split_path(workdir, item["filename"])
        if loc is None:
            continue
        case_id, path = loc
        lines = item.get("line_range") or [item["line_number"]]
        conf = {"HIGH": 0.9, "MEDIUM": 0.7, "LOW": 0.5}.get(item["issue_confidence"], 0.5)
        found.append((case_id, Finding(
            file=path,
            line_start=min(lines),
            line_end=max(lines),
            category=_bandit_category(item["test_id"]),
            severity=Severity(item["issue_severity"].lower()),
            explanation=f"{item['test_id']}: {item['issue_text']}",
            confidence=conf,
            source="bandit",
            rule=item["test_id"],
        )))
    return found


def _mypy_one(case_dir: Path) -> list[tuple[str, Finding]]:
    py_files = [str(p) for p in case_dir.rglob("*.py")]
    if not py_files:
        return []
    # A neutral config file, so mypy doesn't pick up this project's own strict settings.
    config = case_dir.parent / "mypy_neutral.ini"
    if not config.exists():
        config.write_text("[mypy]\n", encoding="utf-8")
    out = _run(
        [str(BIN / "python"), "-m", "mypy", *py_files, "--config-file", str(config), "--check-untyped-defs",
         "--ignore-missing-imports", "--no-incremental", "--explicit-package-bases", "-O", "json"],
        cwd=case_dir,
    )
    found: list[tuple[str, Finding]] = []
    for line in out.splitlines():
        if not line.startswith("{"):
            continue
        item = json.loads(line)
        if item.get("severity") != "error" or item.get("code") in MYPY_IGNORED_CODES:
            continue
        path = normalize_path(str(Path(item["file"])).replace("\\", "/"))
        line_no = max(1, int(item["line"]))
        found.append((case_dir.name, Finding(
            file=path,
            line_start=line_no,
            line_end=max(line_no, int(item.get("end_line") or line_no)),
            category=_mypy_category(item.get("code"), item["message"]),
            severity=Severity.MEDIUM,
            explanation=f"{item.get('code')}: {item['message']}",
            confidence=0.6,
            source="mypy",
            rule=item.get("code"),
        )))
    return found


def run_linters(cases: list[Case], workdir: Path) -> dict[str, list[Finding]]:
    """Return linter findings per case id, restricted to lines the change adds."""
    _write_cases(cases, workdir)
    raw: list[tuple[str, Finding]] = []
    if any(c.files for c in cases):
        raw += _ruff(workdir)
        raw += _bandit(workdir)
        case_dirs = [workdir / c.id for c in cases if c.files]
        with ThreadPoolExecutor(max_workers=6) as pool:
            for result in pool.map(_mypy_one, case_dirs):
                raw += result
    by_case: dict[str, list[Finding]] = {c.id: [] for c in cases}
    allowed = {c.id: reviewable_lines(c) for c in cases}
    for case_id, finding in raw:
        lines = allowed.get(case_id, {}).get(normalize_path(finding.file), set())
        if any(n in lines for n in range(finding.line_start, finding.line_end + 1)):
            by_case[case_id].append(finding)
    return by_case
