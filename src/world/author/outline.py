"""What a repo looks like, in a few lines: for writers who talk about code without reading it."""

from __future__ import annotations

import ast
import builtins
import re

BUILTINS = set(dir(builtins)) | {"self", "super"}

CODE_EXT = r"(?:py|pyi|ts|tsx|js|jsx|go|rs|rb|java|sql|md|toml|yaml|yml|json|cfg|ini|sh)"
# Spans in `backticks` that name code: calls, files, API routes and snake_case names.
CALL = re.compile(r"([A-Za-z_][\w]*)\s*\(")
FILE = re.compile(rf"(?<![\w/.-])([\w./-]+\.{CODE_EXT})\b")
ROUTE = re.compile(r"(/v\d+(?:/[\w{}:.-]+)+)")
IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9]*(?:_[A-Za-z0-9]+)+$")
OPAQUE_ID = re.compile(r"^[a-z]{2,5}_[0-9a-zA-Z]{4,}$")  # evt_92c1e0, ep_7f3a91, whsec_x1y2


def outline(files: dict[str, str], limit: int = 8000, focus: list[str] | None = None) -> str:
    """Files with their top-level names. With ``focus`` (directories), only files under them are
    listed; the rest of the repo is summarised as directories with file counts."""
    lines: list[str] = []
    inside = sorted(p for p in files if not focus or any(p == f or p.startswith(f.rstrip("/") + "/") for f in focus))
    if focus:
        rest = [p for p in files if p not in set(inside)]
        if rest:
            lines.append(f"(outside {', '.join(focus)}: {len(rest)} files)")
            lines += [f"  {d}/: {n} files" for d, n in _dirs(rest, budget=limit // 4)]
    for path in inside:
        text = files[path]
        if path.endswith(".py"):
            lines += _py(path, text)
        elif re.search(r"\.[cm]?[jt]sx?$", path) and not path.endswith(".d.ts"):
            lines += _ts(path, text)
        elif path.endswith(".md"):
            heads = [ln.strip() for ln in text.splitlines() if ln.startswith("#")][:8]
            lines.append(path + (": " + " | ".join(h.lstrip("# ") for h in heads) if heads else ""))
        else:
            lines.append(path)
    out = "\n".join(lines)
    return out if len(out) <= limit else out[:limit] + "\n... (truncated; read files for the rest)"


def _dirs(paths: list[str], budget: int) -> list[tuple[str, int]]:
    """Directories covering ``paths``, as deep as fits in about ``budget`` characters."""
    best: list[tuple[str, int]] = []
    for depth in range(1, 6):
        counts: dict[str, int] = {}
        for p in paths:
            parts = p.split("/")[:-1]
            d = "/".join(parts[:depth]) or "."
            counts[d] = counts.get(d, 0) + 1
        out = sorted(counts.items())
        if best and sum(len(d) + 12 for d, _ in out) > budget:
            break
        best = out
    return best


TS_TEST = re.compile(r"\.(test|spec)\.[cm]?[jt]sx?$")
TS_DECL = re.compile(
    r"^export\s+(?:default\s+)?(?:declare\s+)?(?:abstract\s+)?(?:async\s+)?"
    r"(function\*?|class|interface|type|enum|const|let|var)\s+([A-Za-z_$][\w$]*)"
    r"([^\n]*)", re.M)
TS_REEXPORT = re.compile(r"^export\s+(?:\*|\{[^}]*\})\s+from\s+[\"']([^\"']+)", re.M)


def _ts(path: str, text: str) -> list[str]:
    """TypeScript/JavaScript, by regex: exported names (with a function's parameters), or a test count."""
    if TS_TEST.search(path):
        n = len(re.findall(r"^\s*(?:it|test)(?:\.\w+)?\(", text, re.M))
        return [f"{path}: {n} tests"]
    lines = [path]
    for kind, name, tail in TS_DECL.findall(text):
        if kind.startswith("function"):
            sig = re.match(r"\s*(?:<[^>]*>)?\s*\(([^)]*)\)", tail)
            params = re.sub(r"\s+", " ", sig.group(1)).strip()[:60] if sig else ""
            lines.append(f"  function {name}({params})")
        elif kind in ("const", "let", "var"):
            arrow = re.match(r"\s*(?::[^=]*)?=\s*(?:async\s*)?\(([^)]*)\)\s*(?::[^=]*)?=>", tail)
            lines.append(f"  const {name}" + (f"({re.sub(chr(92) + 's+', ' ', arrow.group(1)).strip()[:60]})" if arrow else ""))
        else:
            lines.append(f"  {kind} {name}")
    lines += [f"  export * from {m}" for m in TS_REEXPORT.findall(text)]
    return lines[:25]


def _py(path: str, text: str) -> list[str]:
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return [path]
    if path.split("/")[-1].startswith("test_"):
        tests = [n.name for n in tree.body if isinstance(n, ast.FunctionDef) and n.name.startswith("test")]
        return [f"{path}: {len(tests)} tests"]
    doc = (ast.get_docstring(tree) or "").strip().splitlines()
    lines = [path + (f"  # {doc[0]}" if doc else "")]
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            methods = [n.name for n in node.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                       and (not n.name.startswith("_") or n.name == "__init__")]
            lines.append(f"  class {node.name}: {', '.join(methods)}")
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and not node.name.startswith("_"):
            lines.append(f"  def {node.name}({ast.unparse(node.args)})")
        elif isinstance(node, ast.Assign) and all(isinstance(t, ast.Name) and t.id.isupper() for t in node.targets):
            lines.append(f"  {', '.join(t.id for t in node.targets)} = {ast.unparse(node.value)[:40]}")
    return lines


def unknown_code(text: str, corpus: str) -> list[str]:
    """Code named in `backticks` that appears nowhere in the company's code, PRs or plans."""
    missing: list[str] = []
    for span in re.findall(r"`([^`\n]+)`", text):
        names = CALL.findall(span) + FILE.findall(span) + ROUTE.findall(span)
        if IDENT.match(span) and not OPAQUE_ID.match(span):
            names.append(span)
        for name in names:
            key = name.split("/")[-1] if FILE.fullmatch(name) else name
            key = key.split("{")[0].rstrip("/")
            if key in BUILTINS:
                continue
            if key and key not in corpus and name not in missing:
                missing.append(name)
    return missing
