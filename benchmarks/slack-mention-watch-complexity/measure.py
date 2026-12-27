#!/usr/bin/env python3
"""Static size and complexity numbers for skills/slack/slack-mention-watch.

Reads the source files only: nothing is imported, started or sent. Prints one JSON object.

Cyclomatic complexity of a function, from its `ast`:
  1 + one for each if / elif, conditional expression, for, while, except, `for` and `if` of a
  comprehension, match case, and each `and` / `or` operand after the first.
A nested function is counted on its own, not in the function around it. A lambda is counted in
the function around it. Module level code is not counted.
"""
import ast
import io
import json
import re
import statistics
import tokenize
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SKILL = REPO / "skills" / "slack" / "slack-mention-watch"
MODULES = ("watch_mentions", "review_spawn", "dashboard", "dashboard_ctl", "dashboard_remote",
           "make_icons")
DEFS = (ast.FunctionDef, ast.AsyncFunctionDef)
SETTING = re.compile(r"(?:SLACK|HERMES|TYPESAFE|JIRA)_[A-Z0-9_]+")
READERS = {"env", "cfg", "_path", "_argv", "dotenv"}  # the helpers that look a setting up
ROUTE = re.compile(r"/(?:api/\w+|apple-touch-icon\.png|favicon\.ico)?")
FILE = (r"~/\.hermes/\S+slack-\S+|\.slack-[\w-]+\.json|slack-[\w-]+\.(?:log|out)"
        r"|slack-followup-files|slack_dashboard_resume_")


def own_nodes(fn):
    """The nodes of a function without those of the functions nested in it."""
    todo = list(ast.iter_child_nodes(fn))
    while todo:
        n = todo.pop()
        yield n
        if not isinstance(n, (*DEFS, ast.ClassDef)):
            todo += ast.iter_child_nodes(n)


def complexity(fn):
    total = 1
    for n in own_nodes(fn):
        if isinstance(n, (ast.If, ast.IfExp, ast.For, ast.AsyncFor, ast.While, ast.ExceptHandler,
                          ast.match_case)):
            total += 1
        elif isinstance(n, ast.comprehension):
            total += 1 + len(n.ifs)
        elif isinstance(n, ast.BoolOp):
            total += len(n.values) - 1
    return total


def functions(tree):
    """(dotted name, node) of every function and method, nested ones too."""
    def walk(node, prefix):
        for n in ast.iter_child_nodes(node):
            if isinstance(n, (*DEFS, ast.ClassDef)):
                if isinstance(n, DEFS):
                    yield prefix + n.name, n
                yield from walk(n, prefix + n.name + ".")
            else:
                yield from walk(n, prefix)
    return list(walk(tree, ""))


def docstrings(tree):
    """ids of the constants that are docstrings."""
    return {id(n.body[0].value) for n in ast.walk(tree)
            if isinstance(n, (ast.Module, ast.ClassDef, *DEFS)) and n.body
            and isinstance(n.body[0], ast.Expr) and isinstance(n.body[0].value, ast.Constant)
            and isinstance(n.body[0].value.value, str)}


def code_lines(src, tree, skip=()):
    """Lines that hold code: not blank, not only a comment, not in a docstring, not in `skip`."""
    lines = set()
    for t in tokenize.generate_tokens(io.StringIO(src).readline):
        if t.type not in (tokenize.COMMENT, tokenize.NL, tokenize.NEWLINE, tokenize.INDENT,
                          tokenize.DEDENT, tokenize.ENDMARKER):
            lines.update(range(t.start[0], t.end[0] + 1))
    docs = docstrings(tree)
    for n in ast.walk(tree):
        if id(n) in docs:
            lines -= set(range(n.lineno, n.end_lineno + 1))
    return len(lines - set(skip))


def callee(call):
    f = call.func
    return f.attr if isinstance(f, ast.Attribute) else f.id if isinstance(f, ast.Name) else ""


def on(call, name):
    f = call.func
    return isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) and f.value.id == name


def page_parts(page, first):
    """Line counts of the page string in dashboard.py, by language."""
    rows = page.split("\n")
    at = {k: next(i for i, l in enumerate(rows) if l.startswith(k))
          for k in ("<style>", "</style>", "<script", "</script>")}
    css, js = at["</style>"] - at["<style>"] - 1, at["</script>"] - at["<script"] - 1
    return {"first_line": first, "lines": len(rows) - 1, "css": css, "js": js,
            "html": len(rows) - 1 - css - js}


def measure(name):
    path = SKILL / "scripts" / f"{name}.py"
    src = path.read_text()
    tree = ast.parse(src)
    fns = functions(tree)
    out = {"lines": len(src.splitlines())}
    page = next((n.value for n in tree.body if isinstance(n, ast.Assign)
                 and getattr(n.targets[0], "id", "") == "PAGE"), None)
    inside = range(page.lineno, page.end_lineno + 1) if page else ()
    if page:
        out["page"] = page_parts(page.value, page.lineno)
    out["python_lines"] = out["lines"] - len(inside)
    out["code_lines"] = code_lines(src, tree, inside)
    rows = [{"module": name, "function": q, "line": n.lineno,
             "lines": n.end_lineno - n.lineno + 1, "complexity": complexity(n)} for q, n in fns]
    cc = [r["complexity"] for r in rows]
    out["functions"] = len(rows)
    out["complexity"] = {"sum": sum(cc), "median": statistics.median(cc), "max": max(cc),
                         "over_10": sum(c > 10 for c in cc), "over_20": sum(c > 20 for c in cc)}

    def where(node):
        """The innermost function around a node."""
        around = [(n.end_lineno - n.lineno, q) for q, n in fns
                  if n.lineno <= node.lineno <= n.end_lineno]
        return min(around)[1] if around else "(module)"

    docs = docstrings(tree)
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call)]
    texts = [n for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)
             and id(n) not in docs and n is not page]
    first = [(c, c.args[0].value) for c in calls if c.args and isinstance(c.args[0], ast.Constant)
             and isinstance(c.args[0].value, str)]
    out["settings"] = sorted({s for c, s in first if SETTING.fullmatch(s) and (
        callee(c) in READERS or ast.unparse(c.func) == "os.environ.get")})
    out["launches"] = [f"{c.lineno} {where(c)} {ast.unparse(c.func)}"
                       for c in sorted(calls, key=lambda c: c.lineno)
                       if re.search(r"\bsubprocess\.(run|Popen)\b", ast.unparse(c.func))]
    out["locks"] = [f"{c.lineno} {ast.unparse(c.func)}" for c in calls
                    if ast.unparse(c.func) in ("threading.Lock", "fcntl.flock")]
    out["threads"] = [f"{c.lineno} {where(c)}" for c in calls
                      if ast.unparse(c.func) == "threading.Thread"]
    out["regexes"] = sum(on(c, "re") for c in calls)
    out["imports"] = sorted({m for n in ast.walk(tree) if isinstance(n, (ast.Import, ast.ImportFrom))
                             for m in ([n.module] if isinstance(n, ast.ImportFrom)
                                       else [a.name for a in n.names]) if m in MODULES})
    if name in ("dashboard", "dashboard_remote"):
        out["routes"] = sorted({n.value for n in texts if ROUTE.fullmatch(n.value)})
    out["files"] = sorted({n.value for n in texts if re.fullmatch(FILE, n.value)})
    return out, rows


def tests():
    """tests/test_<module>.py: lines and test methods. make_icons has none."""
    out = {}
    for m in MODULES:
        p = REPO / "tests" / f"test_{m}.py"
        if p.exists():
            src = p.read_text()
            out[m] = {"lines": len(src.splitlines()), "code_lines": code_lines(src, ast.parse(src)),
                      "tests": sum(q.split(".")[-1].startswith("test")
                                   for q, _ in functions(ast.parse(src)))}
    return out


def self_check():
    """The rule on a function counted by hand: 1 + if + elif + and + for + comprehension + its if
    + except + conditional expression; the nested function has its own 2."""
    src = ("def f(a):\n if a and a > 1: pass\n elif a: pass\n for x in [y for y in a if y]: pass\n"
           " try: pass\n except OSError: pass\n def g(): return 1 if a else 2\n return 1 if a else 2\n")
    got = [(q, complexity(n)) for q, n in functions(ast.parse(src))]
    assert got == [("f", 9), ("f.g", 2)], got


def main():
    self_check()
    modules, rows = {}, []
    for m in MODULES:
        modules[m], r = measure(m)
        rows += r
    names = sorted({s for m in modules.values() for s in m["settings"]})
    doc = (SKILL / "SKILL.md").read_text()
    t = tests()
    total = {k: sum(m[k] for m in modules.values()) for k in
             ("lines", "python_lines", "code_lines", "functions", "regexes")}
    total["launches"] = sum(len(m["launches"]) for m in modules.values())
    total["complexity"] = sum(m["complexity"]["sum"] for m in modules.values())
    total["test_lines"] = sum(x["lines"] for x in t.values())
    total["test_code_lines"] = sum(x["code_lines"] for x in t.values())
    total["tests"] = sum(x["tests"] for x in t.values())
    print(json.dumps({
        "version": re.search(r"^version:\s*(\S+)", doc, re.M)[1],
        "total": total, "modules": modules, "tests": t,
        "settings": {"count": len(names), "names": names,
                     "not_in_skill_md": [s for s in names if s not in doc]},
        "docs_lines": {f: len((SKILL / f).read_text().splitlines())
                       for f in ("SKILL.md", "README.md", "DESIGN.md", "CHANGELOG.md")},
        "most_complex": sorted(rows, key=lambda r: (-r["complexity"], -r["lines"]))[:15],
        "longest": sorted(rows, key=lambda r: (-r["lines"], -r["complexity"]))[:10],
    }, indent=1))


if __name__ == "__main__":
    main()
