"""Stage 2: the LLM reviewer (and the plain single-prompt baseline, which shares this code
with a different prompt and no verifier)."""

from __future__ import annotations

from typing import Any

from pydantic import ValidationError

from review_eval.diff import normalize_path, render_numbered
from review_eval.llm import OllamaClient
from review_eval.models import Case, Category, Finding, Severity, SuggestedFix
from review_eval.prompts import Prompt


def findings_schema() -> dict[str, Any]:
    """JSON schema passed to Ollama's structured output. Field order is the order the model
    writes them in, so the explanation comes before the category and the fix."""
    item = {
        "type": "object",
        "properties": {
            "file": {"type": "string"},
            "line_start": {"type": "integer"},
            "line_end": {"type": "integer"},
            "explanation": {"type": "string"},
            "category": {"type": "string", "enum": [c.value for c in Category]},
            "severity": {"type": "string", "enum": [s.value for s in Severity]},
            "suggested_fix": {
                "type": "object",
                "properties": {"original": {"type": "string"}, "replacement": {"type": "string"}},
                "required": ["original", "replacement"],
            },
            "confidence": {"type": "number"},
        },
        "required": ["file", "line_start", "line_end", "explanation", "category", "severity",
                     "suggested_fix", "confidence"],
    }
    return {"type": "object", "properties": {"findings": {"type": "array", "items": item}},
            "required": ["findings"]}


def render_prompt(prompt: Prompt, case: Case) -> str:
    return prompt.render(title=case.title, description=case.description, diff=render_numbered(case.diff))


def parse_findings(data: dict[str, Any], source: str) -> tuple[list[Finding], int]:
    """Turn the model's JSON into Findings. Returns (findings, number of items rejected)."""
    findings: list[Finding] = []
    rejected = 0
    for item in data.get("findings", []):
        if not isinstance(item, dict):
            rejected += 1
            continue
        try:
            raw_fix = item.get("suggested_fix")
            fix: SuggestedFix | None = None
            if isinstance(raw_fix, dict):
                original = " ".join(str(raw_fix.get("original", "")).split())
                replacement = " ".join(str(raw_fix.get("replacement", "")).split())
                if original and original != replacement:  # skip empty "fixes" and ones that change nothing
                    fix = SuggestedFix(
                        original=str(raw_fix["original"]), replacement=str(raw_fix.get("replacement", ""))
                    )
            confidence = float(item.get("confidence", 0.5))
            findings.append(
                Finding(
                    file=normalize_path(str(item["file"])),
                    line_start=max(1, int(item["line_start"])),
                    line_end=max(1, int(item.get("line_end") or item["line_start"])),
                    category=item["category"],
                    severity=item["severity"],
                    explanation=str(item.get("explanation", "")),
                    suggested_fix=fix,
                    confidence=min(1.0, max(0.0, confidence)),
                    source=source,
                )
            )
        except (KeyError, TypeError, ValueError, ValidationError):
            rejected += 1
    return findings, rejected


def review(client: OllamaClient, case: Case, prompt: Prompt, stage: str) -> tuple[list[Finding], str | None]:
    """Run one review. Returns (findings, error message or None)."""
    result = client.chat(stage, case.id, prompt.system, render_prompt(prompt, case), findings_schema())
    if result.data is None:
        return [], result.call.error or "LLM call failed"
    findings, _ = parse_findings(result.data, source=stage)
    return findings, None
