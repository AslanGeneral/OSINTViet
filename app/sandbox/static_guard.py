"""Static safety checks for LLM-generated sandbox code.

The sandbox is a timeout/environment boundary, not a container.  This module
adds a deterministic first line of defence: generated code may only import a
small allowlist of pure standard-library modules, may not call process, file or
network primitives, and may not reach dunder attributes used in sandbox
escapes.  The operating-system limits in ``runner.py`` remain the second line.
"""

from __future__ import annotations

import ast
from typing import Optional

MAX_SANDBOX_CODE_CHARS = 12_000

# Pure, deterministic modules that a numeric simulation can reasonably need.
ALLOWED_MODULES = frozenset(
    {
        "cmath",
        "collections",
        "dataclasses",
        "decimal",
        "enum",
        "fractions",
        "functools",
        "itertools",
        "json",
        "math",
        "numbers",
        "operator",
        "random",
        "statistics",
        "typing",
    }
)

# Builtins that can read/write files, execute code, inspect frames or mutate
# the interpreter state.
BLOCKED_CALLS = frozenset(
    {
        "__import__",
        "breakpoint",
        "compile",
        "delattr",
        "dir",
        "eval",
        "exec",
        "getattr",
        "globals",
        "input",
        "locals",
        "memoryview",
        "open",
        "setattr",
        "vars",
    }
)


def _import_root(node: ast.AST) -> Optional[str]:
    if isinstance(node, ast.Import):
        return node.names[0].name.split(".")[0] if node.names else None
    if isinstance(node, ast.ImportFrom):
        return (node.module or "").split(".")[0] or None
    return None


def validate_sandbox_source(code: str) -> Optional[str]:
    """Return a human-readable violation, or ``None`` when the source is safe."""
    if not isinstance(code, str) or not code.strip():
        return "code is empty"
    if len(code) > MAX_SANDBOX_CODE_CHARS:
        return f"code exceeds {MAX_SANDBOX_CODE_CHARS} characters"

    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        return f"code has a syntax error: {exc}"

    for node in ast.walk(tree):
        root = _import_root(node)
        if root is not None and root not in ALLOWED_MODULES:
            return f"import of module {root!r} is not allowed"

        if isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Name) and func.id in BLOCKED_CALLS:
                return f"call to {func.id!r} is not allowed"
            if isinstance(func, ast.Attribute) and func.attr in BLOCKED_CALLS:
                return f"call to attribute {func.attr!r} is not allowed"

        if isinstance(node, ast.Attribute) and node.attr.startswith("__"):
            return f"access to dunder attribute {node.attr!r} is not allowed"

        if isinstance(node, ast.Name) and node.id.startswith("__"):
            return f"use of dunder name {node.id!r} is not allowed"

    return None


__all__ = ["ALLOWED_MODULES", "MAX_SANDBOX_CODE_CHARS", "validate_sandbox_source"]
