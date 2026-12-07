"""Load QuixBugs and reviewbench into one list of review cases.

QuixBugs: every program gives two cases that differ only in the buggy line:
  qb-<name>-buggy  the original buggy program, one labelled bug
  qb-<name>-clean  the same file with the official fix applied, no bugs (any finding is a
                   false positive)
Each program is presented as a new file, so the whole program is under review.

reviewbench: the Python cases from datasets/v1 (7 with labelled bugs, 2 clean), reviewed as
diffs. Full file text is known only for files the diff creates.

The dev/test split is fixed in datasets/splits.json (made once with a fixed seed), so the
run's --seed never moves a test program into the dev set. Prompts are tuned on dev only;
all reviewbench cases are held out in test.
"""

from __future__ import annotations

import json
import random
from pathlib import Path
from typing import Literal

from review_eval.diff import new_file_diff, parse_diff
from review_eval.models import Case, ExpectedIssue

Split = Literal["dev", "test", "all"]

DATASETS_DIR = Path(__file__).resolve().parent.parent / "datasets"
QUIXBUGS_DIR = DATASETS_DIR / "quixbugs"
REVIEWBENCH_DIR = DATASETS_DIR / "reviewbench"
SPLITS_FILE = DATASETS_DIR / "splits.json"
SPLIT_SEED = 20261205
DEV_PROGRAMS = 10


def _case_id(name: str) -> str:
    return name.replace("_", "-").lower()


def load_quixbugs(root: Path = QUIXBUGS_DIR) -> list[Case]:
    labels = json.loads((root / "ground_truth.json").read_text(encoding="utf-8"))["bugs"]
    cases: list[Case] = []
    for bug in labels:
        name = bug["program"]
        path = bug["file"]
        title = f"Add {name}"
        description = (
            f"Adds `{path}`. The docstring at the end of the module describes the intended "
            "input, output and examples."
        )
        issue = ExpectedIssue(
            file=path,
            line_start=bug["line_start"],
            line_end=bug["line_end"],
            category=bug["category"],
            severity=bug["severity"],
            description=bug["description"],
        )
        for variant, folder, issues in (
            ("buggy", "python_programs", [issue]),
            ("clean", "clean_programs", []),
        ):
            text = (root / folder / f"{name}.py").read_text(encoding="utf-8")
            cases.append(
                Case(
                    id=f"qb-{_case_id(name)}-{variant}",
                    dataset="quixbugs",
                    title=title,
                    description=description,
                    diff=new_file_diff(path, text),
                    expected_issues=issues,
                    files={path: text},
                    program=name,
                )
            )
    return cases


def load_reviewbench(root: Path = REVIEWBENCH_DIR) -> list[Case]:
    cases: list[Case] = []
    for meta_path in sorted((root / "cases").glob("py-*.json")):
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        diff = meta_path.with_suffix(".diff").read_text(encoding="utf-8")
        files = {
            f.path: "\n".join(text for _, text in sorted(f.added_lines().items())) + "\n"
            for f in parse_diff(diff)
            if f.is_new
        }
        cases.append(
            Case(
                id=f"rb-{meta['id']}",
                dataset="reviewbench",
                title=meta["title"],
                description=meta["description"],
                diff=diff,
                expected_issues=[ExpectedIssue(**i) for i in meta["expected_issues"]],
                files=files,
            )
        )
    return cases


def make_splits(programs: list[str]) -> dict[str, list[str]]:
    shuffled = sorted(programs)
    random.Random(SPLIT_SEED).shuffle(shuffled)
    return {"dev": sorted(shuffled[:DEV_PROGRAMS]), "test": sorted(shuffled[DEV_PROGRAMS:])}


def load_splits(programs: list[str]) -> dict[str, list[str]]:
    if not SPLITS_FILE.exists():
        splits = make_splits(programs)
        payload = {"seed": SPLIT_SEED, "note": "Fixed once; do not regenerate.", **splits}
        SPLITS_FILE.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    data = json.loads(SPLITS_FILE.read_text(encoding="utf-8"))
    return {"dev": data["dev"], "test": data["test"]}


def load_cases(split: Split) -> list[Case]:
    quixbugs = load_quixbugs()
    splits = load_splits(sorted({c.program for c in quixbugs if c.program}))
    if split == "all":
        return quixbugs + load_reviewbench()
    chosen = set(splits[split])
    selected = [c for c in quixbugs if c.program in chosen]
    if split == "test":
        selected += load_reviewbench()
    return selected
