"""Stage 3: challenge each LLM finding, and keep only those backed by evidence in the code.

The verifier is not asked to simulate execution: on the dev split an 8B model's hand
traces were often invented (it "ran" a loop that never terminates and reported a result).
It is asked instead whether the cited code really does what the claim says, and whether
that contradicts the stated intent.

A finding is kept only if all of these hold:
1. It points at a file in the change and a line the change adds (otherwise it is about
   code the reviewer never saw, or a hallucinated location).
2. The verifier model, told that many claims are wrong, still says "confirmed".
3. The verifier's evidence quote really appears in the file within `window` lines of the
   cited location. This is checked in code, not trusted from the model.
"""

from __future__ import annotations

import re
from typing import Any

from review_eval.diff import normalize_path, parse_diff, render_numbered
from review_eval.llm import OllamaClient
from review_eval.models import Case, Finding, Verification
from review_eval.prompts import Prompt

_RENDERED_PREFIX = re.compile(r"^\d+\s[+\- ](\s|$)")


def verifier_schema() -> dict[str, Any]:
    """The quote and the two descriptions come before the verdict, so the model has to read
    the code and the stated intent before deciding (field order is generation order)."""
    return {
        "type": "object",
        "properties": {
            "evidence_quote": {"type": "string"},
            "what_the_code_does": {"type": "string"},
            "intended_behaviour": {"type": "string"},
            "verdict": {"type": "string", "enum": ["confirmed", "refuted", "uncertain"]},
        },
        "required": ["evidence_quote", "what_the_code_does", "intended_behaviour", "verdict"],
    }


def _norm(text: str) -> str:
    return " ".join(text.split())


def new_side_lines(case: Case) -> dict[str, dict[int, str]]:
    return {normalize_path(f.path): f.new_side_lines() for f in parse_diff(case.diff) if not f.is_deleted}


def location_in_change(case: Case, finding: Finding) -> bool:
    added = {normalize_path(f.path): set(f.added_lines()) for f in parse_diff(case.diff)}
    lines = added.get(normalize_path(finding.file), set())
    return any(n in lines for n in range(finding.line_start, finding.line_end + 1))


def evidence_found(case: Case, finding: Finding, quote: str, window: int) -> bool:
    """True if every non-empty line of `quote` appears (whitespace-insensitive) in the file
    within `window` lines of the finding."""
    lines = new_side_lines(case).get(normalize_path(finding.file), {})
    nearby = [
        _norm(text)
        for n, text in lines.items()
        if finding.line_start - window <= n <= finding.line_end + window
    ]
    quote_lines = []
    for raw in quote.replace("\r\n", "\n").split("\n"):
        s = raw.strip()
        # Models sometimes copy the rendered diff's "  12 + " prefix or a bare "+ " marker.
        m = _RENDERED_PREFIX.match(s)
        if m:
            s = s[m.end():]
        elif s[:2] in ("+ ", "- "):
            s = s[2:]
        s = _norm(s)
        if s:
            quote_lines.append(s)
    if not quote_lines or sum(len(q) for q in quote_lines) < 3:
        return False
    return all(any(q in line for line in nearby) for q in quote_lines)


def verify(client: OllamaClient, case: Case, finding: Finding, prompt: Prompt, window: int) -> Verification:
    if not location_in_change(case, finding):
        return Verification(verdict="refuted", kept=False, drop_reason="cited location is not in the change")
    user = prompt.render(
        title=case.title,
        description=case.description,
        diff=render_numbered(case.diff),
        file=finding.file,
        line_start=finding.line_start,
        line_end=finding.line_end,
        category=finding.category.value,
        explanation=finding.explanation,
    )
    result = client.chat("verifier", case.id, prompt.system, user, verifier_schema())
    if result.data is None:
        return Verification(verdict="error", kept=False, drop_reason=result.call.error or "LLM call failed")
    verdict = str(result.data.get("verdict", "uncertain"))
    if verdict not in ("confirmed", "refuted", "uncertain"):
        verdict = "uncertain"
    quote = str(result.data.get("evidence_quote", ""))
    found = evidence_found(case, finding, quote, window) if verdict == "confirmed" else False
    d = result.data
    reasoning = (
        f"Code does: {d.get('what_the_code_does', '')}\nIntended: {d.get('intended_behaviour', '')}"
    )
    v = Verification(
        verdict=verdict,  # type: ignore[arg-type]
        evidence_quote=quote,
        reasoning=reasoning,
        evidence_found=found,
    )
    if verdict != "confirmed":
        v.drop_reason = f"verifier said {verdict}"
    elif not found:
        v.drop_reason = "evidence quote not found near the cited lines"
    else:
        v.kept = True
    return v
