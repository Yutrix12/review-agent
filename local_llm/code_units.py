"""Split Python source into reviewable windows that fit a small model's context.

Real files are long, so an agent reviews them a window at a time. A window is a run of
whole top-level units (functions, classes; a class too big for one window is split into
its methods), never cut mid-function, up to a size budget. Each window carries the context
a reviewer needs to judge intent without the rest of the file:

* the module's imports and module-level constants;
* for a method, its class header (class line, docstring and class attributes);
* signatures and first docstring line of same-file functions the window calls;
* lines elsewhere in the file that call the window's functions, showing how their results
  are used (caller usage is one of the intent sources).

Line numbers are those of the original file. Files that don't parse fall back to plain
line-based windows.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass, field

DEFAULT_BUDGET_CHARS = 9000
CONTEXT_BUDGET_CHARS = 2500


@dataclass
class Unit:
    name: str  # qualified, e.g. "Parser.parse" or "load"
    kind: str  # function / class / method / module
    start: int  # 1-based, inclusive, including decorators
    end: int


@dataclass
class Window:
    file: str
    start: int
    end: int
    units: list[Unit]
    code: str  # numbered lines start..end
    context: str  # numbered context lines, possibly empty
    names: list[str] = field(default_factory=list)  # function/method names defined in the window


def _numbered(lines: list[str], start: int, end: int) -> str:
    return "\n".join(f"{n:5d}  {lines[n - 1]}" for n in range(start, end + 1) if 1 <= n <= len(lines))


def _span(node: ast.AST) -> tuple[int, int]:
    deco = [d.lineno for d in getattr(node, "decorator_list", [])]
    start = min([node.lineno, *deco])  # type: ignore[attr-defined]
    return start, node.end_lineno or node.lineno  # type: ignore[attr-defined]


def _units(tree: ast.Module, lines: list[str], budget: int) -> list[Unit]:
    units: list[Unit] = []
    for node in tree.body:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            s, e = _span(node)
            units.append(Unit(node.name, "function", s, e))
        elif isinstance(node, ast.ClassDef):
            s, e = _span(node)
            size = sum(len(x) + 1 for x in lines[s - 1:e])
            methods = [m for m in node.body if isinstance(m, ast.FunctionDef | ast.AsyncFunctionDef)]
            if size <= budget or not methods:
                units.append(Unit(node.name, "class", s, e))
            else:
                for m in methods:
                    ms, me = _span(m)
                    units.append(Unit(f"{node.name}.{m.name}", "method", ms, me))
    return units


def _class_header(tree: ast.Module, lines: list[str], class_name: str) -> str:
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == class_name:
            method_lines = [m.lineno for m in node.body if isinstance(m, ast.FunctionDef | ast.AsyncFunctionDef)]
            first_method = method_lines[0] if method_lines else (node.end_lineno or node.lineno)
            start, _ = _span(node)
            return _numbered(lines, start, min(first_method - 1, start + 30))
    return ""


MODULE_DOC_LINES = 25


def _module_header(tree: ast.Module, lines: list[str]) -> str:
    """Imports, short module-level assignments, and module-level documentation strings
    (wherever they are in the file; long ones are cut to their first lines)."""
    keep: list[tuple[int, int]] = []
    for node in tree.body:
        s, e = node.lineno, node.end_lineno or node.lineno
        if isinstance(node, ast.Import | ast.ImportFrom | ast.Assign | ast.AnnAssign):
            if e - s <= 5:
                keep.append((s, e))
        elif isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
            keep.append((s, min(e, s + MODULE_DOC_LINES - 1)))
    return "\n".join(_numbered(lines, s, e) for s, e in keep)


def _defs(tree: ast.Module) -> dict[str, ast.FunctionDef | ast.AsyncFunctionDef]:
    out: dict[str, ast.FunctionDef | ast.AsyncFunctionDef] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            out.setdefault(node.name, node)
    return out


def _called_names(tree: ast.Module, start: int, end: int) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and start <= getattr(node, "lineno", 0) <= end:
            f = node.func
            if isinstance(f, ast.Name):
                names.add(f.id)
            elif isinstance(f, ast.Attribute):
                names.add(f.attr)
    return names


def _signature_line(fn: ast.FunctionDef | ast.AsyncFunctionDef, lines: list[str]) -> str:
    doc = ast.get_docstring(fn)
    first = (doc or "").strip().splitlines()[0] if doc else ""
    sig = lines[fn.lineno - 1].strip()
    return f"{fn.lineno:5d}  {sig}" + (f"   # {first}" if first else "")


INTENT_BUDGET_CHARS = 2000


def intent_at(text: str, line: int) -> str:
    """Intent stated in the code for the innermost function covering `line`: its signature
    (all lines up to the body), its docstring and its comment lines, numbered. Empty if the
    file doesn't parse or no function covers the line. Used to judge a test's expectation
    against what the code itself says, not only against one quote picked by a model."""
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return ""
    lines = text.replace("\r\n", "\n").split("\n")
    best: ast.FunctionDef | ast.AsyncFunctionDef | None = None
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            s, e = _span(node)
            if s <= line <= e and (best is None or s >= _span(best)[0]):
                best = node
    if best is None:
        return ""
    s, e = _span(best)
    body_start = best.body[0].lineno
    keep = set(range(s, body_start))
    first = best.body[0]
    if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) and isinstance(first.value.value, str):
        keep |= set(range(first.lineno, (first.end_lineno or first.lineno) + 1))
    keep |= {n for n in range(body_start, e + 1) if lines[n - 1].lstrip().startswith("#") or "  #" in lines[n - 1]}
    out = "\n".join(f"{n:5d}  {lines[n - 1]}" for n in sorted(keep))
    return out[:INTENT_BUDGET_CHARS]


def _caller_lines(tree: ast.Module, lines: list[str], names: set[str], start: int, end: int) -> list[str]:
    out: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        ln = getattr(node, "lineno", 0)
        if start <= ln <= end:
            continue
        f = node.func
        called = f.id if isinstance(f, ast.Name) else f.attr if isinstance(f, ast.Attribute) else None
        if called in names:
            out.append(f"{ln:5d}  {lines[ln - 1].strip()}")
    return sorted(set(out), key=lambda x: int(x.split()[0]))


def windows(path: str, text: str, budget: int = DEFAULT_BUDGET_CHARS) -> list[Window]:
    lines = text.replace("\r\n", "\n").split("\n")
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return _line_windows(path, lines, budget)
    units = _units(tree, lines, budget)
    if not units:
        return _line_windows(path, lines, budget)
    groups: list[list[Unit]] = []
    size = 0
    for u in units:
        u_size = sum(len(x) + 1 for x in lines[u.start - 1:u.end])
        if groups and size + u_size <= budget:
            groups[-1].append(u)
            size += u_size
        else:
            groups.append([u])
            size = u_size
    defs = _defs(tree)
    header = _module_header(tree, lines)
    out: list[Window] = []
    for g in groups:
        start, end = g[0].start, g[-1].end
        if sum(len(x) + 1 for x in lines[start - 1:end]) > budget:  # one huge function: cut by lines
            out += _line_windows(path, lines, budget, start, end)
            continue
        names = {u.name.split(".")[-1] for u in g}
        ctx_parts = [header] if header else []
        for cls in sorted({u.name.split(".")[0] for u in g if u.kind == "method"}):
            ctx_parts.append(_class_header(tree, lines, cls))
        callees = [_signature_line(defs[n], lines) for n in sorted(_called_names(tree, start, end) - names)
                   if n in defs and not start <= defs[n].lineno <= end]
        if callees:
            ctx_parts.append("# same-file functions this code calls:\n" + "\n".join(callees))
        callers = _caller_lines(tree, lines, names, start, end)
        if callers:
            ctx_parts.append("# elsewhere in this file, calls to this code:\n" + "\n".join(callers[:15]))
        context = "\n".join(p for p in ctx_parts if p)[:CONTEXT_BUDGET_CHARS]
        out.append(Window(path, start, end, g, _numbered(lines, start, end), context, sorted(names)))
    return out


def _line_windows(path: str, lines: list[str], budget: int, start: int = 1, end: int | None = None) -> list[Window]:
    end = end or len(lines)
    out: list[Window] = []
    s = start
    while s <= end:
        e, size = s, 0
        while e <= end and size + len(lines[e - 1]) + 1 <= budget:
            size += len(lines[e - 1]) + 1
            e += 1
        e = max(e - 1, s)
        out.append(Window(path, s, e, [Unit("lines", "module", s, e)], _numbered(lines, s, e), ""))
        s = e + 1
    return out
