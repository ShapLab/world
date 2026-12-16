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


def outline(files: dict[str, str], limit: int = 8000) -> str:
    lines: list[str] = []
    for path in sorted(files):
        text = files[path]
        if path.endswith(".py"):
            lines += _py(path, text)
        elif path.endswith(".md"):
            heads = [ln.strip() for ln in text.splitlines() if ln.startswith("#")][:8]
            lines.append(path + (": " + " | ".join(h.lstrip("# ") for h in heads) if heads else ""))
        else:
            lines.append(path)
    out = "\n".join(lines)
    return out if len(out) <= limit else out[:limit] + "\n... (truncated; read files for the rest)"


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
