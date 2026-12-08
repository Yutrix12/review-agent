"""Review a script with every agent and apply their fixes one at a time, keeping only fixes that are safe.

    python fix.py samples/dijkstra.py
    python fix.py samples/dijkstra.py --agents correctness,security

The agents run one after another, each on the code as the agents before it left it, in this order:
correctness, security, design, optimisation, redundancy. So a later agent never reviews a bug that an
earlier one already fixed, and two agents can't both fix the same thing.

Each fix is applied on its own and checked with the script's docstring examples (doctest), run in a
separate Python process before and after the fix:
  - correctness and security fixes are kept only if every example that passed still passes;
  - design, optimisation and redundancy fixes must not change any example's result at all;
  - a fix that breaks the import, times out, edits the examples themselves, or whose text can't be
    found in the code is rejected.

The original script is never changed. Output: results/<script>.fixed.py, results/<script>.fix.diff and
results/<script>.fix_report.json (every finding, what happened to it and why).
"""

from __future__ import annotations

import argparse
import ast
import builtins
import difflib
import json
import subprocess
import symtable
import sys
import tempfile
import textwrap
from pathlib import Path

from review import AGENTS, RESULTS, ROOT, review_code

ORDER = ["correctness", "security", "design", "optimisation", "redundancy"]
FIXES_BUGS = {"correctness", "security"}  # may change results, as long as nothing that worked breaks
EXAMPLES_TIMEOUT_S = 60
MARKER = "@@EXAMPLES@@"
MODULE_NAMES = {"__name__", "__file__", "__doc__", "__spec__", "__loader__", "__package__", "__builtins__",
                "__path__", "__cached__", "__annotations__", "__dict__"}

# Runs in a separate process: imports the script from a file and runs every docstring example in it,
# recording each one's outcome and output.
RUNNER = r'''
import doctest, importlib.util, json, sys, traceback

result = {"import_error": None, "examples": {}}
try:
    spec = importlib.util.spec_from_file_location("reviewed_script", sys.argv[1])
    module = importlib.util.module_from_spec(spec)
    sys.modules["reviewed_script"] = module
    spec.loader.exec_module(module)
except BaseException as exc:
    result["import_error"] = f"{type(exc).__name__}: {exc}"
else:
    class Recorder(doctest.DocTestRunner):
        def _record(self, test, example, status, got):
            index = next(i for i, e in enumerate(test.examples) if e is example)
            name = test.name.removeprefix("reviewed_script.")
            result["examples"][f"{name} #{index + 1}"] = {
                "status": status, "got": got, "source": example.source, "want": example.want}

        def report_success(self, out, test, example, got):
            self._record(test, example, "pass", got)

        def report_failure(self, out, test, example, got):
            self._record(test, example, "fail", got)

        def report_unexpected_exception(self, out, test, example, exc_info):
            self._record(test, example, "fail", "".join(traceback.format_exception_only(*exc_info[:2])).strip())

    runner = Recorder(verbose=False)
    for test in doctest.DocTestFinder().find(module, "reviewed_script"):
        runner.run(test, out=lambda text: None)
print("''' + MARKER + r'''" + json.dumps(result))
'''


def run_examples(code: str) -> dict:
    """Run the code's docstring examples in a fresh process. Returns import_error, timeout, examples."""
    with tempfile.TemporaryDirectory() as tmp:
        target = Path(tmp) / "reviewed_script.py"
        target.write_text(code, encoding="utf-8")
        runner = Path(tmp) / "_run_examples.py"
        runner.write_text(RUNNER, encoding="utf-8")
        try:
            run = subprocess.run([sys.executable, "-I", str(runner), str(target)], capture_output=True,
                                 cwd=tmp, timeout=EXAMPLES_TIMEOUT_S, check=False)
        except subprocess.TimeoutExpired:
            return {"import_error": None, "timeout": True, "examples": {}}
    for line in reversed(run.stdout.decode("utf-8", errors="replace").splitlines()):
        if line.startswith(MARKER):
            return {**json.loads(line[len(MARKER):]), "timeout": False}
    tail = run.stderr.decode("utf-8", errors="replace").strip()[-500:]
    return {"import_error": f"the example runner crashed: {tail}", "timeout": False, "examples": {}}


def undefined_names(code: str) -> set[str]:
    """Global names the code uses but never defines (a missing import, a typo). Checked without running it."""
    if any(isinstance(n, ast.ImportFrom) and any(a.name == "*" for a in n.names) for n in ast.walk(ast.parse(code))):
        return set()  # `from x import *` can define anything
    top = symtable.symtable(code, "<script>", "exec")
    defined = {s.get_name() for s in top.get_symbols() if s.is_local()} | set(dir(builtins)) | MODULE_NAMES
    used: set[str] = set()

    def walk(table: symtable.SymbolTable) -> None:
        for s in table.get_symbols():
            if s.is_declared_global() and s.is_assigned():
                defined.add(s.get_name())  # `global x; x = ...` inside a function
            elif s.is_referenced() and s.is_global() and not s.is_local():
                used.add(s.get_name())
        for child in table.get_children():
            walk(child)

    walk(top)
    return used - defined


def _closest(starts: list[int], hint: int) -> int | None:
    """Of several matching line numbers, the one nearest the line the agent pointed at (None on a tie)."""
    ranked = sorted(starts, key=lambda s: abs(s - hint))
    if len(ranked) > 1 and abs(ranked[0] - hint) == abs(ranked[1] - hint):
        return None
    return ranked[0]


def apply_fix(code: str, fix: dict, line_hint: int) -> tuple[str | None, str]:
    """Replace the fix's original text with its replacement. Returns (new code or None, how/why not)."""
    original, replacement = fix["original"], fix["replacement"]
    if not original.strip():
        return None, "the agent gave no code to replace"

    # 1. The exact text, once (or nearest the reported line if it appears more than once).
    if not original.endswith("\n"):
        replacement = replacement.rstrip("\n")
    elif replacement and not replacement.endswith("\n"):
        replacement += "\n"
    offsets, at = [], code.find(original)
    while at != -1:
        offsets.append(at)
        at = code.find(original, at + 1)
    if offsets:
        by_line = {code.count("\n", 0, o) + 1: o for o in offsets}
        line = _closest(list(by_line), line_hint)
        if line is None:
            return None, f"the code to replace appears {len(offsets)} times"
        o, end = by_line[line], by_line[line] + len(original)
        if not replacement.strip() and (o == 0 or code[o - 1] == "\n") and code[end:end + 1] == "\n":
            end += 1  # deleting whole lines: take the line break too, don't leave a blank line
        return code[:o] + replacement + code[end:], "exact"

    # 2. The same lines with different indentation: re-indent the replacement to where the code sits.
    lines = code.split("\n")
    want = [l.strip() for l in original.strip("\n").split("\n")]
    hits = [i + 1 for i in range(len(lines) - len(want) + 1)
            if [l.strip() for l in lines[i:i + len(want)]] == want]
    if not hits:
        return None, "the code to replace isn't in the script"
    line = _closest(hits, line_hint)
    if line is None:
        return None, f"the code to replace appears {len(hits)} times"
    i = line - 1
    indent = lines[i][:len(lines[i]) - len(lines[i].lstrip())]
    new = replacement.strip("\n").split("\n") if replacement.strip() else []
    first = next((l for l in new if l.strip()), "")
    base = first[:len(first) - len(first.lstrip())]
    new = [(indent + l[len(base):] if l.startswith(base) else indent + l.lstrip()) if l.strip() else "" for l in new]
    lines[i:i + len(want)] = new
    return "\n".join(lines), "matched ignoring indentation"


def check(agent: str, before: dict, after: dict) -> tuple[str | None, list[str]]:
    """Why the fix must be rejected (None if it may stay), and which failing examples it made pass."""
    if after["timeout"]:
        return f"the examples didn't finish within {EXAMPLES_TIMEOUT_S}s after the fix", []
    if after["import_error"]:
        return f"the script no longer imports: {after['import_error']}", []
    b, a = before["examples"], after["examples"]
    if {k: (v["source"], v["want"]) for k, v in b.items()} != {k: (v["source"], v["want"]) for k, v in a.items()}:
        return "the fix edits the docstring examples, so they can't check it; review it by hand", []
    if agent in FIXES_BUGS:
        broke = [k for k in b if b[k]["status"] == "pass" and a[k]["status"] != "pass"]
        if broke:
            return "examples that passed now fail: " + ", ".join(broke), []
    else:
        changed = [k for k in b if (b[k]["status"], b[k]["got"]) != (a[k]["status"], a[k]["got"])]
        if changed:
            return "this agent must not change behaviour, but these examples changed: " + ", ".join(changed), []
    return None, [k for k in b if b[k]["status"] != "pass" and a[k]["status"] == "pass"]


def summary(examples: dict) -> str:
    if examples["timeout"]:
        return "examples timed out"
    if examples["import_error"]:
        return f"doesn't import ({examples['import_error']})"
    ex = examples["examples"].values()
    return f"{sum(e['status'] == 'pass' for e in ex)}/{len(ex)} docstring examples pass"


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("script", type=Path, help="the Python script to review and fix")
    ap.add_argument("--agents", default=",".join(ORDER), help="comma-separated, run in the order given")
    ap.add_argument("--model", default="", help="Claude Code model alias, e.g. opus or sonnet (default: its own)")
    args = ap.parse_args()

    if not args.script.is_file():
        sys.exit(f"no such file: {args.script}")
    agents = [a.strip() for a in args.agents.split(",") if a.strip()]
    missing = [a for a in agents if not (AGENTS / f"{a}.md").is_file()]
    if missing or not agents:
        sys.exit(f"no such agent: {', '.join(missing) or '(none given)'}")

    original = args.script.read_text(encoding="utf-8")
    code, examples = original, run_examples(original)
    start = summary(examples)
    print(f"{args.script.name}: {start}")
    if examples["timeout"] or examples["import_error"]:
        print("   (fixes can only be checked for importing, not for behaviour)")
    elif not examples["examples"]:
        print("   (no docstring examples: fixes are checked only for importing, not for behaviour)")

    report, total_cost = [], 0.0
    for agent in agents:
        findings, cost, models = review_code(AGENTS / f"{agent}.md", args.script.name, code, args.model)
        total_cost += cost
        print(f"\n== {agent}: {len(findings)} finding(s), ${cost:.3f}")
        for f in findings:
            entry = {"agent": agent, "line_start": f["line_start"], "line_end": f["line_end"],
                     "category": f["category"], "severity": f["severity"], "confidence": f["confidence"],
                     "explanation": f["explanation"], "suggested_fix": f["suggested_fix"]}
            new, how = apply_fix(code, f["suggested_fix"], f["line_start"])
            fixed_examples: list[str] = []
            if new is None:
                entry.update(status="not applied", reason=how)
            elif new == code:
                entry.update(status="not applied", reason="the fix changes nothing")
            else:
                try:
                    compile(new, args.script.name, "exec")
                    new_names = undefined_names(new) - undefined_names(code)
                    if new_names:
                        reason = "the fix uses names that aren't defined or imported: " + ", ".join(sorted(new_names))
                    else:
                        after = run_examples(new)
                        reason, fixed_examples = check(agent, examples, after)
                except SyntaxError as exc:
                    reason = f"the fix is not valid Python: {exc.msg} (line {exc.lineno})"
                if reason:
                    entry.update(status="rejected", reason=reason)
                else:
                    code, examples = new, after
                    entry.update(status="applied", reason=how, makes_examples_pass=fixed_examples)
            report.append(entry)

            lines = f"{f['line_start']}" if f["line_start"] == f["line_end"] else f"{f['line_start']}-{f['line_end']}"
            print(f"\n   line {lines} [{f['severity']}, {f['category']}]: {entry['status'].upper()}")
            print(textwrap.indent(textwrap.fill(f["explanation"], 92), "      "))
            if entry["status"] != "applied":
                print(f"      why: {entry['reason']}")
            elif fixed_examples:
                print(f"      now passes: {', '.join(fixed_examples)}")

    RESULTS.mkdir(exist_ok=True)
    stem = args.script.stem
    fixed_file, diff_file, report_file = (RESULTS / f"{stem}.fixed.py", RESULTS / f"{stem}.fix.diff",
                                          RESULTS / f"{stem}.fix_report.json")
    fixed_file.write_text(code, encoding="utf-8")
    diff = "".join(difflib.unified_diff(original.splitlines(keepends=True), code.splitlines(keepends=True),
                                        fromfile=args.script.name, tofile=fixed_file.name))
    diff_file.write_text(diff, encoding="utf-8")
    end = summary(examples)
    report_file.write_text(json.dumps({"script": str(args.script), "agents": agents, "examples_before": start,
                                       "examples_after": end, "cost_usd": round(total_cost, 4),
                                       "findings": report}, indent=2), encoding="utf-8")

    counts = {s: sum(e["status"] == s for e in report) for s in ("applied", "rejected", "not applied")}
    print(f"\n== {counts['applied']} applied, {counts['rejected']} rejected, {counts['not applied']} not applied;"
          f" ${total_cost:.3f}")
    print(f"   before: {start}\n   after:  {end}")
    for path in (fixed_file, diff_file, report_file):
        print(f"   {path.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
