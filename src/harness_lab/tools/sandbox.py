"""Stage 3 Part 3.1 — Sandboxed local tool suite (stdlib + `core.sandbox`, no `pydantic_ai`)."""

from __future__ import annotations

import ast
import asyncio
import math
import re
import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

from harness_lab.core.sandbox import (
    SandboxViolationError,
    get_sandbox_root,
    resolve_sandbox_path,
    sandbox_db_path,
)

MAX_MATH_EXPR_LENGTH = 256
MAX_MATH_AST_DEPTH = 20
MAX_MATH_EXPONENT = 100
MAX_DB_ROWS = 500
MAX_HEAD_LINES = 500

ALLOWED_READONLY_CMDS: frozenset[str] = frozenset({"wc", "grep", "head", "ls"})

_WC_FLAGS: frozenset[str] = frozenset({"-l", "-w", "-c", "-m"})
_LS_FLAGS: frozenset[str] = frozenset({"-l", "-1"})
_GREP_FLAGS: frozenset[str] = frozenset({"-n", "-i", "-c", "-F", "-H"})

_PROTECTED_PREFIXES = (".env.",)
_PROTECTED_EXACT = frozenset({"agents.md", ".env", ".tool_outputs"})
_PROTECTED_SUFFIXES = (".pem", ".key")

_DISALLOWED_SQL_KEYWORDS = frozenset(
    {
        "INSERT",
        "UPDATE",
        "DELETE",
        "DROP",
        "ALTER",
        "CREATE",
        "REPLACE",
        "ATTACH",
        "DETACH",
        "VACUUM",
        "REINDEX",
        "PRAGMA",
        "BEGIN",
        "COMMIT",
        "ROLLBACK",
        "TRIGGER",
    }
)
_SQL_WORD_RE = re.compile(r"\b[A-Za-z_][A-Za-z0-9_]*\b")

_BINARY_OPS: dict[type[ast.operator], Callable[[float, float], float]] = {
    ast.Add: lambda a, b: a + b,
    ast.Sub: lambda a, b: a - b,
    ast.Mult: lambda a, b: a * b,
    ast.Div: lambda a, b: a / b,
    ast.FloorDiv: lambda a, b: a // b,
    ast.Mod: lambda a, b: a % b,
    ast.Pow: lambda a, b: a**b,
}

_UNARY_OPS: dict[type[ast.unaryop], Callable[[float], float]] = {
    ast.UAdd: lambda a: +a,
    ast.USub: lambda a: -a,
}


def _eval_math_node(node: ast.AST, *, depth: int) -> float:
    """Recursively evaluate a whitelisted arithmetic AST node."""
    if depth > MAX_MATH_AST_DEPTH:
        raise ValueError(f"Expression exceeds max AST depth of {MAX_MATH_AST_DEPTH}.")

    if isinstance(node, ast.Expression):
        return _eval_math_node(node.body, depth=depth + 1)

    if isinstance(node, ast.Constant):
        value = node.value
        if isinstance(value, bool) or not isinstance(value, int | float):
            raise ValueError(f"Only numeric constants are allowed, got {type(value).__name__}.")
        num = float(value)
        if not math.isfinite(num):
            raise ValueError("Non-finite numeric constants are not allowed.")
        return num

    if isinstance(node, ast.UnaryOp):
        unary_fn = _UNARY_OPS.get(type(node.op))
        if unary_fn is None:
            raise ValueError(f"Unsupported unary operator: {type(node.op).__name__}.")
        return unary_fn(_eval_math_node(node.operand, depth=depth + 1))

    if isinstance(node, ast.BinOp):
        bin_fn = _BINARY_OPS.get(type(node.op))
        if bin_fn is None:
            raise ValueError(f"Unsupported binary operator: {type(node.op).__name__}.")
        left = _eval_math_node(node.left, depth=depth + 1)
        right = _eval_math_node(node.right, depth=depth + 1)
        if isinstance(node.op, ast.Div | ast.FloorDiv | ast.Mod) and right == 0.0:
            raise ValueError("Division or modulo by zero is not allowed.")
        if isinstance(node.op, ast.Pow):
            if abs(right) > MAX_MATH_EXPONENT:
                raise ValueError(
                    f"Exponent magnitude {abs(right)} exceeds limit of {MAX_MATH_EXPONENT}."
                )
            if left == 0.0 and right < 0.0:
                raise ValueError("Zero cannot be raised to a negative power.")
        try:
            result = bin_fn(left, right)
        except OverflowError as exc:
            raise ValueError("Arithmetic result overflowed.") from exc
        if not math.isfinite(result):
            raise ValueError("Arithmetic result is not finite.")
        return result

    raise ValueError(f"Disallowed syntax in math expression: {type(node).__name__}.")


def eval_math(expression: str) -> str:
    """Safely evaluate a basic arithmetic expression via Python's AST (never `eval()`)."""
    if not isinstance(expression, str) or not expression.strip():
        raise ValueError("expression must be a non-empty arithmetic string.")
    stripped = expression.strip()
    if len(stripped) > MAX_MATH_EXPR_LENGTH:
        raise ValueError(f"expression exceeds max length of {MAX_MATH_EXPR_LENGTH} characters.")

    try:
        tree = ast.parse(stripped, mode="eval")
    except SyntaxError as exc:
        raise ValueError(f"Invalid arithmetic syntax: {exc.msg}") from exc

    value = _eval_math_node(tree, depth=0)
    if value.is_integer():
        return str(int(value))
    return str(round(value, 10))


def _resolve_root(sandbox_root: Path | str | None) -> Path:
    return Path(sandbox_root).resolve() if sandbox_root is not None else get_sandbox_root()


def _is_hidden_name(name: str) -> bool:
    low = name.lower()
    return (
        low in _PROTECTED_EXACT
        or low.startswith(_PROTECTED_PREFIXES)
        or low.endswith(_PROTECTED_SUFFIXES)
    )


def _is_inside_tool_outputs(resolved: Path, root: Path) -> bool:
    rel = resolved.relative_to(root)
    return bool(rel.parts) and rel.parts[0] == ".tool_outputs"


def list_files(
    subdir: str = ".",
    *,
    sandbox_root: Path | str | None = None,
) -> list[str]:
    """List sorted relative paths inside `sandbox_data/`, hiding protected and escape entries."""
    root = _resolve_root(sandbox_root)
    target = resolve_sandbox_path(
        subdir,
        sandbox_root=root,
        must_exist=True,
        allow_root=True,
    )
    if not target.is_dir():
        raise ValueError(f"Sandbox path '{subdir}' is not a directory.")

    entries: list[str] = []
    for child in target.iterdir():
        if _is_hidden_name(child.name):
            continue
        try:
            resolved_child = child.resolve(strict=True)
        except OSError:
            continue
        if not resolved_child.is_relative_to(root):
            continue
        if _is_inside_tool_outputs(resolved_child, root):
            continue
        if any(_is_hidden_name(part) for part in resolved_child.relative_to(root).parts):
            continue
        rel = child.relative_to(root).as_posix()
        if resolved_child.is_dir():
            rel += "/"
        entries.append(rel)
    return sorted(entries)


def read_file(
    path: str,
    start_line: int | None = None,
    end_line: int | None = None,
    *,
    sandbox_root: Path | str | None = None,
) -> str:
    """Read UTF-8 text (or 1-indexed inclusive line slice) from a file inside `sandbox_data/`."""
    resolved = resolve_sandbox_path(
        path,
        sandbox_root=sandbox_root,
        must_exist=True,
        allow_root=False,
    )
    if resolved.is_dir():
        raise ValueError(f"Path '{path}' is a directory; pass a file path inside sandbox_data/.")

    if start_line is not None and start_line < 1:
        raise ValueError("start_line must be >= 1 (1-indexed).")
    if end_line is not None and end_line < 1:
        raise ValueError("end_line must be >= 1 (1-indexed).")
    if start_line is not None and end_line is not None and start_line > end_line:
        raise ValueError(f"start_line ({start_line}) cannot exceed end_line ({end_line}).")

    try:
        text = resolved.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError(f"File '{path}' is not valid UTF-8 text.") from exc

    if start_line is None and end_line is None:
        return text

    lines = text.splitlines(keepends=True)
    start_idx = (start_line - 1) if start_line is not None else 0
    end_idx = end_line if end_line is not None else len(lines)
    return "".join(lines[start_idx:end_idx])


def write_note(
    filename: str,
    content: str,
    *,
    sandbox_root: Path | str | None = None,
) -> str:
    """Write UTF-8 content to a file inside `sandbox_data/` (excluding `.tool_outputs/`)."""
    if not isinstance(content, str):
        raise ValueError("content must be a string.")
    root = _resolve_root(sandbox_root)
    resolved = resolve_sandbox_path(
        filename,
        sandbox_root=root,
        must_exist=False,
        allow_root=False,
    )
    if _is_inside_tool_outputs(resolved, root):
        raise SandboxViolationError(
            "Writing directly to '.tool_outputs/' is reserved for harness artifact spills."
        )
    if resolved.exists() and resolved.is_dir():
        raise ValueError(f"Target '{filename}' is an existing directory.")

    resolved.parent.mkdir(parents=True, exist_ok=True)
    encoded = content.encode("utf-8")
    resolved.write_bytes(encoded)
    rel_path = resolved.relative_to(root).as_posix()
    return f"Wrote {len(encoded)} bytes to {rel_path}"


def _validate_readonly_sql(sql: str) -> str:
    if not isinstance(sql, str) or not sql.strip():
        raise ValueError("sql must be a non-empty SELECT or WITH query.")

    cleaned = sql.strip()
    if cleaned.endswith(";"):
        cleaned = cleaned[:-1].strip()
    if not cleaned:
        raise ValueError("sql must be a non-empty SELECT or WITH query.")
    if ";" in cleaned:
        raise ValueError("Multiple SQL statements (';') are not allowed.")
    if "--" in cleaned or "/*" in cleaned or "*/" in cleaned:
        raise ValueError("SQL comments ('--', '/*', '*/') are not allowed.")

    words = [match.group(0).upper() for match in _SQL_WORD_RE.finditer(cleaned)]
    if not words or words[0] not in {"SELECT", "WITH"}:
        raise ValueError("Only read-only SELECT or WITH queries are permitted.")
    for word in words:
        if word in _DISALLOWED_SQL_KEYWORDS:
            raise ValueError(f"Disallowed SQL keyword '{word}' in read-only query.")
    return cleaned


def query_sandbox_db(
    sql: str,
    db_name: str = "sample_lab.db",
    *,
    max_rows: int = 50,
    sandbox_root: Path | str | None = None,
) -> dict[str, Any]:
    """Run a validated read-only SQLite query against a database inside `sandbox_data/`."""
    if (
        not isinstance(max_rows, int)
        or isinstance(max_rows, bool)
        or not (1 <= max_rows <= MAX_DB_ROWS)
    ):
        raise ValueError(f"max_rows must be an integer between 1 and {MAX_DB_ROWS}.")

    db_path = sandbox_db_path(db_name, sandbox_root=sandbox_root)
    if not db_path.exists():
        raise FileNotFoundError(f"Sandbox database does not exist: {db_path.name}")

    validated_sql = _validate_readonly_sql(sql)
    conn = sqlite3.connect(f"{db_path.as_uri()}?mode=ro", uri=True, timeout=5.0)
    try:
        conn.execute("PRAGMA query_only = ON")
        cursor = conn.execute(validated_sql)
        columns = [desc[0] for desc in (cursor.description or [])]
        fetched = cursor.fetchmany(max_rows + 1)
    except sqlite3.Error as exc:
        raise ValueError(f"SQLite query error: {exc}") from exc
    finally:
        conn.close()

    truncated = len(fetched) > max_rows
    rows = [list(row) for row in fetched[:max_rows]]
    return {
        "columns": columns,
        "rows": rows,
        "row_count": len(rows),
        "truncated": truncated,
    }


async def aquery_sandbox_db(
    sql: str,
    db_name: str = "sample_lab.db",
    *,
    max_rows: int = 50,
    sandbox_root: Path | str | None = None,
) -> dict[str, Any]:
    """Async wrapper around `query_sandbox_db` using `asyncio.to_thread`."""
    return await asyncio.to_thread(
        query_sandbox_db,
        sql,
        db_name,
        max_rows=max_rows,
        sandbox_root=sandbox_root,
    )


def _validate_sandbox_rel_path(
    arg: str,
    *,
    root: Path,
    allow_root: bool = False,
    require_file: bool = False,
) -> str:
    resolved = resolve_sandbox_path(
        arg,
        sandbox_root=root,
        must_exist=True,
        allow_root=allow_root,
    )
    if _is_inside_tool_outputs(resolved, root):
        raise SandboxViolationError("Direct access to '.tool_outputs/' via command is blocked.")
    if require_file and not resolved.is_file():
        raise ValueError(f"Path '{arg}' must refer to an existing regular file.")
    rel = resolved.relative_to(root).as_posix()
    return "." if rel == "." else rel


def _build_wc_args(args: list[str], *, root: Path) -> list[str]:
    flags: list[str] = []
    paths: list[str] = []
    for arg in args:
        if arg.startswith("-"):
            if arg not in _WC_FLAGS or paths:
                raise ValueError(f"Disallowed or misplaced wc flag: '{arg}'.")
            flags.append(arg)
        else:
            paths.append(_validate_sandbox_rel_path(arg, root=root, require_file=True))
    if not paths:
        raise ValueError("wc requires at least one file path inside sandbox_data/.")
    return [*flags, *paths]


def _build_head_args(args: list[str], *, root: Path) -> list[str]:
    flags: list[str] = []
    paths: list[str] = []
    idx = 0
    while idx < len(args):
        arg = args[idx]
        if arg == "-n":
            if paths or idx + 1 >= len(args):
                raise ValueError("head '-n' requires a positive integer line count before paths.")
            count_str = args[idx + 1]
            if not count_str.isdigit() or not (1 <= int(count_str) <= MAX_HEAD_LINES):
                raise ValueError(f"head line count must be between 1 and {MAX_HEAD_LINES}.")
            flags.extend(["-n", count_str])
            idx += 2
        elif arg.startswith("-n") and len(arg) > 2:
            if paths:
                raise ValueError("head '-n' flag must appear before file paths.")
            count_str = arg[2:]
            if not count_str.isdigit() or not (1 <= int(count_str) <= MAX_HEAD_LINES):
                raise ValueError(f"head line count must be between 1 and {MAX_HEAD_LINES}.")
            flags.extend(["-n", count_str])
            idx += 1
        elif arg.startswith("-"):
            raise ValueError(f"Disallowed head flag: '{arg}'. Only '-n <count>' is permitted.")
        else:
            paths.append(_validate_sandbox_rel_path(arg, root=root, require_file=True))
            idx += 1
    if not paths:
        raise ValueError("head requires at least one file path inside sandbox_data/.")
    return [*flags, *paths]


def _build_ls_args(args: list[str], *, root: Path) -> list[str]:
    flags: list[str] = []
    paths: list[str] = []
    for arg in args:
        if arg.startswith("-"):
            if arg not in _LS_FLAGS or paths:
                raise ValueError(f"Disallowed or misplaced ls flag: '{arg}'.")
            flags.append(arg)
        else:
            paths.append(
                _validate_sandbox_rel_path(arg, root=root, allow_root=True, require_file=False)
            )
    if not paths:
        paths.append(".")
    return [*flags, *paths]


def _build_grep_args(args: list[str], *, root: Path) -> list[str]:
    flags: list[str] = []
    idx = 0
    while idx < len(args) and args[idx].startswith("-"):
        arg = args[idx]
        if arg == "--":
            idx += 1
            break
        if arg not in _GREP_FLAGS:
            raise ValueError(f"Disallowed grep flag: '{arg}'.")
        flags.append(arg)
        idx += 1

    positional = args[idx:]
    if len(positional) < 2:
        raise ValueError("grep requires a pattern and at least one file path inside sandbox_data/.")
    pattern = positional[0]
    if not pattern:
        raise ValueError("grep pattern must be non-empty.")
    paths = [_validate_sandbox_rel_path(p, root=root, require_file=True) for p in positional[1:]]
    return [*flags, "--", pattern, *paths]


def _filter_ls_stdout(stdout_text: str) -> str:
    kept: list[str] = []
    for line in stdout_text.splitlines():
        token = line.rsplit(maxsplit=1)[-1] if line.strip() else ""
        if token and _is_hidden_name(token):
            continue
        kept.append(line)
    return ("\n".join(kept) + "\n") if kept else ""


async def run_readonly_cmd(
    cmd: Literal["wc", "grep", "head", "ls"],
    args: list[str] | None = None,
    *,
    sandbox_root: Path | str | None = None,
    timeout_s: float = 5.0,
) -> dict[str, Any]:
    """Run an allowlisted read-only command via `create_subprocess_exec(..., shell=False)`."""
    if cmd not in ALLOWED_READONLY_CMDS:
        allowed = ", ".join(sorted(ALLOWED_READONLY_CMDS))
        raise ValueError(f"Command '{cmd}' is not allowed. Allowed commands: {allowed}.")
    if timeout_s <= 0:
        raise ValueError("timeout_s must be positive.")

    raw_args = list(args or [])
    for arg in raw_args:
        if not isinstance(arg, str) or "\x00" in arg:
            raise ValueError("Command arguments must be strings without null bytes.")

    root = _resolve_root(sandbox_root)
    if not root.is_dir():
        raise FileNotFoundError(f"Sandbox root directory does not exist: {root}")

    builders = {
        "wc": _build_wc_args,
        "head": _build_head_args,
        "ls": _build_ls_args,
        "grep": _build_grep_args,
    }
    safe_args = builders[cmd](raw_args, root=root)

    proc = await asyncio.create_subprocess_exec(
        cmd,
        *safe_args,
        cwd=str(root),
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout_bytes, stderr_bytes = await asyncio.wait_for(proc.communicate(), timeout=timeout_s)
    except TimeoutError as exc:
        proc.kill()
        await proc.wait()
        raise TimeoutError(f"Command '{cmd}' timed out after {timeout_s:.1f}s.") from exc

    stdout_text = stdout_bytes.decode("utf-8", errors="replace")
    stderr_text = stderr_bytes.decode("utf-8", errors="replace")
    if cmd == "ls":
        stdout_text = _filter_ls_stdout(stdout_text)

    return {
        "command": [cmd, *safe_args],
        "returncode": proc.returncode,
        "stdout": stdout_text,
        "stderr": stderr_text,
    }
