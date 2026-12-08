"""Review one Python script with the review agents, using Claude Code.

    python review.py samples/binary_search.py                       # every agent in agents/
    python review.py samples/binary_search.py --agent correctness

Each agent is a Markdown file in agents/: its instructions, a line <<<USER>>>, then a template
with {{file}} and {{code}}. Claude Code is called headless (`claude -p`) with no tools, from an
empty folder and without loading any settings, so the agent sees only its instructions and the
script. Findings are printed and saved to results/<script>.<agent>.json.

Needs only Python 3.11+ and Claude Code. Set CLAUDE_CODE_PATH if `claude` isn't found.
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
from pathlib import Path

ROOT = Path(__file__).resolve().parent
AGENTS = ROOT / "agents"
RESULTS = ROOT / "results"
SEPARATOR = "<<<USER>>>"

FINDINGS_SCHEMA = {
    "type": "object",
    "properties": {
        "findings": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "file": {"type": "string"},
                    "line_start": {"type": "integer"},
                    "line_end": {"type": "integer"},
                    "explanation": {"type": "string"},
                    "category": {"type": "string"},
                    "severity": {"type": "string", "enum": ["low", "medium", "high", "critical"]},
                    "suggested_fix": {
                        "type": "object",
                        "properties": {"original": {"type": "string"}, "replacement": {"type": "string"}},
                        "required": ["original", "replacement"],
                    },
                    "confidence": {"type": "number"},
                },
                "required": ["file", "line_start", "line_end", "explanation", "category", "severity",
                             "suggested_fix", "confidence"],
            },
        }
    },
    "required": ["findings"],
}


def find_claude() -> str:
    """$CLAUDE_CODE_PATH, `claude` on PATH, or the copy inside the VS Code extension."""
    if os.environ.get("CLAUDE_CODE_PATH"):
        return os.environ["CLAUDE_CODE_PATH"]
    if found := shutil.which("claude"):
        return found
    pattern = Path.home() / ".vscode" / "extensions" / "anthropic.claude-code-*" / "resources" / "native-binary" / "claude*"
    hits = sorted(glob.glob(str(pattern)))
    if not hits:
        sys.exit("Claude Code not found. Install it or set CLAUDE_CODE_PATH.")
    return hits[-1]


def numbered(code: str) -> str:
    return "\n".join(f"{n:4d}  {line}" for n, line in enumerate(code.replace("\r\n", "\n").split("\n"), 1))


def build_prompt(agent_file: Path, name: str, code: str) -> str:
    raw = agent_file.read_text(encoding="utf-8")
    if SEPARATOR not in raw:
        sys.exit(f"{agent_file}: missing the {SEPARATOR} line")
    instructions, template = raw.split(SEPARATOR, 1)
    user = template.strip().replace("{{file}}", name).replace("{{code}}", numbered(code))
    return instructions.strip() + "\n\n" + user + "\n"


def review_code(agent_file: Path, name: str, code: str, model: str = "") -> tuple[list[dict], float, list[str]]:
    """Run one agent on some code. Returns (findings, cost in USD, models Claude Code used)."""
    result = ask_claude(build_prompt(agent_file, name, code), model)
    findings = result["structured_output"].get("findings", [])
    return findings, float(result.get("total_cost_usd", 0.0)), list(result.get("modelUsage", {}))


def ask_claude(prompt: str, model: str = "", timeout_s: int = 600) -> dict:
    """One headless Claude Code call. Returns its JSON result (with `structured_output`)."""
    cmd = [find_claude(), "-p", "--output-format", "json", "--json-schema", json.dumps(FINDINGS_SCHEMA),
           "--tools", "", "--no-session-persistence", "--setting-sources", ""]
    if model:
        cmd += ["--model", model]
    with tempfile.TemporaryDirectory() as empty:  # no project files or instructions within reach
        run = subprocess.run(cmd, input=prompt.encode("utf-8"), capture_output=True, cwd=empty,
                             timeout=timeout_s, check=False)
    out = run.stdout.decode("utf-8", errors="replace")
    if not out.strip().startswith("{"):
        sys.exit(f"Claude Code failed:\n{out}{run.stderr.decode('utf-8', errors='replace')}")
    result = json.loads(out)
    if result.get("is_error") or not isinstance(result.get("structured_output"), dict):
        sys.exit(f"Claude Code returned no findings: {str(result.get('result'))[:500]}")
    return result


def show(agent: str, script: Path, findings: list[dict], cost: float) -> None:
    print(f"\n== {agent} agent on {script.name}: {len(findings)} finding(s), ${cost:.3f}")
    for i, f in enumerate(findings, 1):
        lines = f"{f['line_start']}" if f["line_start"] == f["line_end"] else f"{f['line_start']}-{f['line_end']}"
        print(f"\n{i}. line {lines}  [{f['severity']}, {f['category']}, confidence {f['confidence']:.2f}]")
        print(textwrap.indent(textwrap.fill(f["explanation"], 96), "   "))
        fix = f["suggested_fix"]
        if fix["original"].strip():
            print("   fix:")
            for line in fix["original"].rstrip("\n").split("\n"):
                print(f"   - {line}")
            for line in fix["replacement"].rstrip("\n").split("\n"):
                print(f"   + {line}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("script", type=Path, help="the Python script to review")
    ap.add_argument("--agent", help="one agent from agents/ (default: all of them)")
    ap.add_argument("--model", default="", help="Claude Code model alias, e.g. opus or sonnet (default: its own)")
    args = ap.parse_args()

    if not args.script.is_file():
        sys.exit(f"no such file: {args.script}")
    agent_files = [AGENTS / f"{args.agent}.md"] if args.agent else sorted(AGENTS.glob("*.md"))
    missing = [a for a in agent_files if not a.is_file()]
    if missing or not agent_files:
        sys.exit(f"no such agent: {missing[0].stem if missing else '(agents/ is empty)'}")

    RESULTS.mkdir(exist_ok=True)
    for agent_file in agent_files:
        code = args.script.read_text(encoding="utf-8")
        findings, cost, models = review_code(agent_file, args.script.name, code, args.model)
        show(agent_file.stem, args.script, findings, cost)
        saved = RESULTS / f"{args.script.stem}.{agent_file.stem}.json"
        saved.write_text(json.dumps({"script": str(args.script), "agent": agent_file.stem, "findings": findings,
                                     "cost_usd": cost, "model": models}, indent=2), encoding="utf-8")
        print(f"\n   saved to {saved.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
