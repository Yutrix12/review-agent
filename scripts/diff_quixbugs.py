"""Print the code differences between each QuixBugs buggy program and its corrected version.

Used once to derive and hand-check datasets/quixbugs/ground_truth.json. The buggy files end
with a docstring describing the intended behaviour; the corrected files don't, so that block
is cut off before comparing.
"""

from __future__ import annotations

import difflib
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent / "datasets" / "quixbugs"


def program_names() -> list[str]:
    return sorted(
        p.stem
        for p in (ROOT / "python_programs").glob("*.py")
        if p.stem != "node" and not p.stem.endswith("_test")
    )


def code_lines(text: str) -> list[str]:
    """Lines of code with the trailing spec docstring removed (it starts with a top-level '\"\"\"')."""
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if line.strip() == '"""' and i > 0 and not line.startswith(" "):
            return lines[:i]
    return lines


def main() -> None:
    for name in program_names():
        buggy = code_lines((ROOT / "python_programs" / f"{name}.py").read_text(encoding="utf-8"))
        fixed = code_lines((ROOT / "correct_python_programs" / f"{name}.py").read_text(encoding="utf-8"))
        a = [ln.rstrip() for ln in buggy]
        b = [ln.rstrip() for ln in fixed]
        sm = difflib.SequenceMatcher(a=a, b=b, autojunk=False)
        hunks = [op for op in sm.get_opcodes() if op[0] != "equal"]
        # Ignore pure blank-line differences.
        hunks = [
            op for op in hunks
            if any(x.strip() for x in a[op[1]:op[2]]) or any(x.strip() for x in b[op[3]:op[4]])
        ]
        print(f"=== {name}  hunks={len(hunks)}")
        for tag, i1, i2, j1, j2 in hunks:
            print(f"  {tag} buggy L{i1 + 1}-{i2} -> fixed L{j1 + 1}-{j2}")
            for x in a[i1:i2]:
                print(f"    - {x}")
            for x in b[j1:j2]:
                print(f"    + {x}")
    sys.stdout.flush()


if __name__ == "__main__":
    main()
