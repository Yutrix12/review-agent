"""Correctness agent: does the code do what it is meant to do?

General design (no assumption that code has docstrings, is pure, or runs on its own):

1. Find. Each file is reviewed a window at a time (code_units.py). Every finding must name
   where the intended behaviour comes from (a universal rule like "doesn't crash on valid
   input", a docstring or comment, a type hint, a name, how callers use the code, or an
   existing test) and quote it, plus a concrete trigger.
2. Reproduce. If the project can be run (an environment is given), the agent writes one
   pytest test for the finding, modelled on how the project's own tests import and set
   things up, and runs it in the project's environment. One retry if the test itself
   could not run.
3. Check. A failing test only counts if the failure comes from the code under review
   (mechanical: the test calls the code, the traceback or assertion is about it) and the
   test's expectation follows from the quoted intent (a separate model call).
4. Evidence level on every finding: reproduced / cited / suspected / not_reproduced
   (see models.FindingEvidence). Nothing is silently dropped; not_reproduced findings are
   kept but reported separately.
"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Any

from local_llm.code_units import Window, intent_at, windows
from local_llm.env import ProjectEnv, RunResult
from local_llm.llm import OllamaClient
from local_llm.models import Case, Category, Finding, FindingEvidence, Severity, SuggestedFix
from local_llm.prompts import Prompt

INTENT_SOURCES = ["universal", "docstring_or_comment", "type_hint", "name_or_signature", "caller_usage",
                  "existing_test"]
MAX_FINDINGS_PER_WINDOW = 4
# About one function plus context. An 8B model reviewing a 9,000-char window often ran past its
# output limit repeating itself and missed details; smaller windows keep its attention local.
WINDOW_CHARS = 4000
MAX_REPRODUCE_PER_CASE = 8
TEST_TIMEOUT_S = 180
OUTPUT_TAIL_CHARS = 2500
_NUMBER_PREFIX = re.compile(r"^\s*\d+\s{2}", re.MULTILINE)
# A probe must assert what should happen; one that expects the failure passes on buggy code.
EXPECTS_FAILURE = re.compile(r"pytest\.raises|pytest\.mark\.xfail|pytest\.fail\(|^\s*except\b", re.MULTILINE)


def find_schema() -> dict[str, Any]:
    item = {
        "type": "object",
        "properties": {
            "line_start": {"type": "integer"},
            "line_end": {"type": "integer"},
            "what_is_wrong": {"type": "string"},
            "intent_source": {"type": "string", "enum": INTENT_SOURCES},
            "intent_quote": {"type": "string"},
            "trigger": {"type": "string"},
            "expected": {"type": "string"},
            "actual": {"type": "string"},
            "confidence": {"type": "number"},
            "fix_original": {"type": "string"},
            "fix_replacement": {"type": "string"},
        },
        "required": ["line_start", "line_end", "what_is_wrong", "intent_source", "intent_quote", "trigger",
                     "expected", "actual", "confidence", "fix_original", "fix_replacement"],
    }
    return {"type": "object", "properties": {"findings": {"type": "array", "items": item}},
            "required": ["findings"]}


def reproduce_schema() -> dict[str, Any]:
    return {"type": "object", "properties": {"test_code": {"type": "string"}}, "required": ["test_code"]}


def check_schema() -> dict[str, Any]:
    return {"type": "object",
            "properties": {"failure_reason": {"type": "string"},
                           "supporting_intent": {"type": "string"},
                           "intended_result": {"type": "string"},
                           "expectation_supported": {"type": "string", "enum": ["yes", "no"]},
                           "verdict": {"type": "string", "enum": ["code_bug", "test_problem"]}},
            "required": ["failure_reason", "supporting_intent", "intended_result", "expectation_supported",
                         "verdict"]}


def module_name(path: str) -> str:
    """Import path of a source file: src/pkg/mod.py -> pkg.mod (leading src/ or lib/ dropped)."""
    parts = list(PurePosixPath(path).with_suffix("").parts)
    if parts and parts[0] in ("src", "lib") and len(parts) > 1:
        parts = parts[1:]
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def _norm(text: str) -> str:
    return " ".join(text.split())


def quote_in(quote: str, window: Window) -> bool:
    """True if the quoted intent really appears in the code or context shown (whitespace-insensitive)."""
    q = _norm(quote.strip().strip("`'\""))
    if len(q) < 4:
        return False
    shown = _norm(_NUMBER_PREFIX.sub("", window.code + "\n" + window.context))
    return q in shown


def _dedupe(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keep the first finding for each line range."""
    seen: set[tuple[int, int]] = set()
    out: list[dict[str, Any]] = []
    for x in items:
        key = (x["line_start"], x["line_end"])
        if key not in seen:
            seen.add(key)
            out.append(x)
    return out


def strip_assert_messages(test_code: str) -> str:
    """Drop the message part of `assert x, "msg"`. pytest already prints both sides of a failed
    comparison, and a model-written message can contradict the assertion it labels, which
    misleads the check. Code that doesn't parse is returned unchanged."""
    try:
        tree = ast.parse(test_code)
    except SyntaxError:
        return test_code
    changed = False
    for node in ast.walk(tree):
        if isinstance(node, ast.Assert) and node.msg is not None:
            node.msg = None
            changed = True
    return ast.unparse(tree) + "\n" if changed else test_code


def enclosing_names(window: Window, line: int) -> list[str]:
    """Names (function, and class for a method) of the units covering `line`."""
    names: list[str] = []
    for u in window.units:
        if u.start <= line <= u.end and u.kind != "module":
            names += u.name.split(".")
    return names


@dataclass
class Prompts:
    find: Prompt
    reproduce: Prompt
    check: Prompt


@dataclass
class RawFinding:
    window: Window
    data: dict[str, Any]


@dataclass
class CorrectnessAgent:
    client: OllamaClient
    prompts: Prompts
    max_reproduce: int = MAX_REPRODUCE_PER_CASE
    # Optional extra, off by default: write and run a test for each finding in the project's
    # environment. The agent's job is to recognise bugs and propose fixes; the evaluation
    # (strict scorer, fix check) measures that without the agent's own tests.
    write_tests: bool = False
    window_chars: int = WINDOW_CHARS
    log: list[str] = field(default_factory=list)

    # ---- 1. find -------------------------------------------------------------------------
    def find(self, case: Case) -> list[RawFinding]:
        project = case.task.repo if case.task else case.title
        found: list[RawFinding] = []
        for path, text in case.files.items():
            if not path.endswith(".py"):
                continue
            for w in windows(path, text, budget=self.window_chars):
                user = self.prompts.find.render(project=project, file=path, context=w.context or "(none)",
                                                start=w.start, end=w.end, code=w.code)
                result = self.client.chat("correctness_find", case.id, self.prompts.find.system, user, find_schema())
                if result.data is None:
                    self.log.append(f"{case.id} {path}:{w.start}: find failed: {result.call.error}")
                    continue
                items = [x for x in result.data.get("findings", []) if isinstance(x, dict)]
                items = [x for x in items if self._lines_ok(x, w)]
                items = _dedupe(items)  # the model sometimes repeats a finding verbatim
                items.sort(key=lambda x: -float(x.get("confidence", 0) or 0))
                found += [RawFinding(w, x) for x in items[:MAX_FINDINGS_PER_WINDOW]]
        return found

    @staticmethod
    def _lines_ok(item: dict[str, Any], w: Window) -> bool:
        try:
            s, e = int(item["line_start"]), int(item["line_end"])
        except (KeyError, TypeError, ValueError):
            return False
        s, e = min(s, e), max(s, e)
        item["line_start"], item["line_end"] = s, e
        return w.start <= s and e <= w.end

    # ---- 2 + 3. reproduce and check ------------------------------------------------------
    def test_example(self, env: ProjectEnv, case: Case, path: str) -> tuple[str, str]:
        """(test file path to place the probe at, text of an existing test that imports the module)."""
        mod = module_name(path)
        hits = [h for h in env.grep(mod) + env.grep(mod.split(".")[-1])
                if re.search(r"(^|/)test_[^/]*\.py$|_test\.py$", h) and h not in case.files]
        if not hits:
            return "test_review_probe.py", ""
        example = env.read_file(hits[0]) or ""
        # imports and fixtures are at the top; keep it short for the model's context
        head = "\n".join(example.splitlines()[:60])
        probe = str(PurePosixPath(hits[0]).parent / "test_review_probe.py")
        return probe, f"# {hits[0]}\n{head}"

    def reproduce(self, case: Case, env: ProjectEnv, raw: RawFinding, probe_path: str,
                  example: str) -> FindingEvidence:
        d, w = raw.data, raw.window
        ev = FindingEvidence(level="suspected", intent_source=d.get("intent_source", "none"),
                             intent_quote=str(d.get("intent_quote", "")), trigger=str(d.get("trigger", "")))
        ev.quote_found = quote_in(ev.intent_quote, w)
        names = enclosing_names(w, int(d["line_start"]))
        previous = ""
        for attempt in (1, 2):
            user = self.prompts.reproduce.render(
                project=case.task.repo if case.task else case.title, file=w.file, module=module_name(w.file),
                line_start=d["line_start"], line_end=d["line_end"], what_is_wrong=d.get("what_is_wrong", ""),
                intent_source=ev.intent_source, intent_quote=ev.intent_quote, trigger=ev.trigger,
                expected=d.get("expected", ""), actual=d.get("actual", ""), code=w.code,
                test_example=example or "(no existing test imports this module)", previous_attempt=previous)
            result = self.client.chat("correctness_reproduce", case.id, self.prompts.reproduce.system, user,
                                      reproduce_schema())
            code = strip_assert_messages(str((result.data or {}).get("test_code", "")))
            if not code.strip():
                ev.test_outcome = "not_run"
                break
            run = env.run_tests([f"{probe_path}::test_review_probe"], overlay={**case.files, probe_path: code},
                                timeout_s=TEST_TIMEOUT_S)
            outcome = classify_run(run, probe_path, w.file, code, names)
            ev.test_code, ev.test_path, ev.test_outcome = code, probe_path, outcome
            ev.test_output = run.output[-OUTPUT_TAIL_CHARS:]
            if outcome != "setup_error" or attempt == 2:
                break
            if EXPECTS_FAILURE.search(code):
                previous = ("\nYour previous test expected the failure (pytest.raises, xfail or try/except). "
                            "Write the test so it asserts the INTENDED behaviour and lets any exception propagate.")
            else:
                previous = ("\nYour previous test could not run. Fix the test (not the code under test). "
                            f"Its output ended with:\n{run.output[-1200:]}")
        if ev.test_outcome == "passed":
            ev.level = "not_reproduced"
        elif ev.test_outcome in ("failed", "timeout"):
            ok, reason = self.check(case, d, ev, w)
            ev.check_reason = reason
            ev.level = "reproduced" if ok else ("cited" if ev.quote_found else "suspected")
        else:
            ev.level = "cited" if ev.quote_found else "suspected"
        return ev

    def check(self, case: Case, d: dict[str, Any], ev: FindingEvidence, w: Window) -> tuple[bool, str]:
        # The checker sees the intent the code itself states (module docs, class header, the
        # function's signature, docstring and comments), not only the finder's chosen quote.
        in_code = "\n".join(x for x in (w.context, intent_at(case.files.get(w.file, ""), int(d["line_start"])))
                            if x.strip())
        user = self.prompts.check.render(what_is_wrong=d.get("what_is_wrong", ""), intent_source=ev.intent_source,
                                         intent_quote=ev.intent_quote, intent_in_code=in_code or "(none)",
                                         trigger=ev.trigger, test_code=ev.test_code,
                                         test_output=ev.test_output[-1500:])
        result = self.client.chat("correctness_check", case.id, self.prompts.check.system, user, check_schema())
        if result.data is None:
            return False, f"check failed: {result.call.error}"
        supported, verdict = result.data.get("expectation_supported"), result.data.get("verdict")
        cited = str(result.data.get("supporting_intent", ""))
        # the supporting line must really be in what the checker was shown (or be the universal rule)
        shown = _norm(_NUMBER_PREFIX.sub("", ev.intent_quote + "\n" + in_code))
        quote = _norm(cited.strip("`'\" "))
        cited_ok = cited.strip().lower() == "universal" or (len(quote) >= 3 and quote in shown)
        ok = verdict == "code_bug" and supported == "yes" and cited_ok
        return ok, (f"[{verdict}, supported: {supported}, cited line found: {cited_ok}] "
                    f"{result.data.get('failure_reason', '')} | intent: {cited[:200]} | "
                    f"intended: {str(result.data.get('intended_result', ''))[:200]}")

    # ---- whole case ----------------------------------------------------------------------
    def review(self, case: Case, env: ProjectEnv | None) -> list[Finding]:
        raws = self.find(case)
        raws.sort(key=lambda r: -float(r.data.get("confidence", 0) or 0))
        examples: dict[str, tuple[str, str]] = {}
        findings: list[Finding] = []
        for i, raw in enumerate(raws):
            d = raw.data
            if self.write_tests and env is not None and i < self.max_reproduce:
                if raw.window.file not in examples:
                    examples[raw.window.file] = self.test_example(env, case, raw.window.file)
                probe, example = examples[raw.window.file]
                ev = self.reproduce(case, env, raw, probe, example)
            else:
                ev = FindingEvidence(level="suspected", intent_source=d.get("intent_source", "none"),
                                     intent_quote=str(d.get("intent_quote", "")), trigger=str(d.get("trigger", "")),
                                     test_outcome="not_run")
                ev.quote_found = quote_in(ev.intent_quote, raw.window)
                ev.level = "cited" if ev.quote_found else "suspected"
            findings.append(to_finding(raw, ev))
        return findings


def classify_run(run: RunResult, probe_path: str, target_file: str, test_code: str, names: list[str]) -> str:
    """failed / passed / timeout / setup_error, from the run and some mechanical checks.

    setup_error: the test never ran properly (collection or import error), it doesn't call the
    code under review at all, or it failed with an exception raised inside the test itself
    rather than in the code under review or an assertion.
    """
    if run.timed_out:
        return "timeout"
    status = run.status(f"{probe_path}::test_review_probe")
    if names and not any(re.search(rf"\b{re.escape(n)}\b", test_code) for n in names):
        return "setup_error"
    if EXPECTS_FAILURE.search(test_code):  # it asserts the bug, not the intended behaviour
        return "setup_error"
    if status == "passed":
        return "passed"
    if status != "failed":
        return "setup_error"
    out = run.output
    if re.search(r"^E\s+(AssertionError|assert )", out, re.MULTILINE) or "AssertionError" in out:
        return "failed"
    # an exception: it must come from the code under review, not from the test's own setup
    target = PurePosixPath(target_file).name
    if re.search(rf"{re.escape(target)}:\d+", out):
        return "failed"
    return "setup_error"


def to_finding(raw: RawFinding, ev: FindingEvidence) -> Finding:
    d = raw.data
    explanation = (f"{d.get('what_is_wrong', '')} Trigger: {d.get('trigger', '')}. Expected: {d.get('expected', '')}. "
                   f"Actual: {d.get('actual', '')}. Intent ({ev.intent_source}): {ev.intent_quote}")
    fix = None
    if str(d.get("fix_original", "")).strip() and str(d.get("fix_replacement", "")) != str(d.get("fix_original", "")):
        fix = SuggestedFix(original=str(d["fix_original"]), replacement=str(d.get("fix_replacement", "")))
    conf = max(0.0, min(1.0, float(d.get("confidence", 0.5) or 0.5)))
    severity = Severity.HIGH if ev.level == "reproduced" else Severity.MEDIUM
    return Finding(file=raw.window.file, line_start=int(d["line_start"]), line_end=int(d["line_end"]),
                   category=Category.LOGIC_ERROR, severity=severity, explanation=explanation, suggested_fix=fix,
                   confidence=conf, source="correctness_agent", evidence=ev)
