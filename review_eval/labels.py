"""Stored verdicts on whether a finding describes a known bug ("match labels").

A label decides a finding/bug pair under the strict matching rule, ahead of tests and the
judge, and is the reference the judge's agreement is measured against. One JSON object per
line in datasets/labels/match_labels.jsonl:

    {"key": "...", "case_id": "...", "issue_index": 0, "lines": "12-12",
     "finding": "first part of the explanation, for people reading the file",
     "verdict": "same" | "partial" | "different", "reason": "...", "labeller": "..."}

The key is a hash of the case, the bug, the finding's place and its explanation, so a
label still applies when the same finding text comes back in a later run, and stops
applying as soon as the reviewer says something different.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from review_eval.datasets import DATASETS_DIR
from review_eval.diff import normalize_path
from review_eval.models import Finding

LABELS_FILE = DATASETS_DIR / "labels" / "match_labels.jsonl"


class MatchLabel(BaseModel):
    key: str
    case_id: str
    issue_index: int
    lines: str = ""
    finding: str = ""
    verdict: Literal["same", "partial", "different"]
    reason: str
    labeller: str


def pair_key(case_id: str, issue_index: int, finding: Finding) -> str:
    material = "\x1f".join([
        case_id,
        str(issue_index),
        normalize_path(finding.file),
        str(finding.line_start),
        str(finding.line_end),
        " ".join(finding.explanation.split()),
    ])
    return hashlib.sha256(material.encode("utf-8")).hexdigest()[:20]


def load_labels(path: Path = LABELS_FILE) -> dict[str, MatchLabel]:
    if not path.exists():
        return {}
    out: dict[str, MatchLabel] = {}
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            label = MatchLabel.model_validate_json(line)
        except ValueError as exc:
            raise SystemExit(f"{path}:{n}: bad label: {exc}") from exc
        if label.key in out and out[label.key].verdict != label.verdict:
            raise SystemExit(f"{path}:{n}: key {label.key} labelled twice with different verdicts")
        out[label.key] = label
    return out


def label_line(label: MatchLabel) -> str:
    return json.dumps(label.model_dump(), ensure_ascii=False)
