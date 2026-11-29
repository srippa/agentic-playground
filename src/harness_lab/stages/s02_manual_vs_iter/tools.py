"""Stage 2 Part 2.1 — Deterministic, framework-free tools and OpenAI tool schemas."""

from __future__ import annotations

import ast
import json
import math
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from types import MappingProxyType
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

DEFAULT_KV_STORE: Mapping[str, str] = MappingProxyType(
    {
        "tokyo_rain_aug_pct": "37",
        "tokyo_avg_high_aug_c": "31.1",
        "lab_memory_gb": "64",
        "safe_wired_ceiling_gb": "46",
        "workhorse_model": "qwen3.8:27b",
        "usd_to_jpy": "152.5",
        "flight_budget_usd": "1200",
    }
)

MAX_MATH_EXPR_LENGTH = 256
MAX_MATH_AST_DEPTH = 20
MAX_MATH_EXPONENT = 100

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


def get_current_time(tz: str = "UTC", *, now_utc: datetime | None = None) -> str:
    """Return the current ISO-8601 timestamp in the given IANA timezone."""
    if not isinstance(tz, str) or not tz.strip():
        raise ValueError("tz must be a non-empty IANA timezone name (e.g., 'UTC', 'Asia/Tokyo').")
    tz_name = tz.strip()
    try:
        zone = ZoneInfo(tz_name)
    except ZoneInfoNotFoundError as exc:
        raise ValueError(
            f"Unknown IANA timezone '{tz_name}'. Examples: 'UTC', 'Asia/Tokyo', 'America/New_York'."
        ) from exc

    base_now = now_utc if now_utc is not None else datetime.now(UTC)
    if base_now.tzinfo is None:
        base_now = base_now.replace(tzinfo=UTC)
    return base_now.astimezone(zone).isoformat(timespec="seconds")


def lookup_kv(key: str, *, store: Mapping[str, str] | None = None) -> str:
    """Look up a key in the deterministic local key-value fixture store."""
    if not isinstance(key, str) or not key.strip():
        raise ValueError("key must be a non-empty string.")
    active_store = store if store is not None else DEFAULT_KV_STORE
    clean_key = key.strip()
    if clean_key not in active_store:
        available = ", ".join(sorted(active_store))
        raise KeyError(f"Key '{clean_key}' not found. Available keys: {available}")
    return active_store[clean_key]


OPENAI_TOOL_SCHEMAS: tuple[dict[str, Any], ...] = (
    {
        "type": "function",
        "function": {
            "name": "get_current_time",
            "description": "Get the current ISO-8601 timestamp in a valid IANA timezone.",
            "parameters": {
                "type": "object",
                "properties": {
                    "tz": {
                        "type": "string",
                        "description": (
                            "IANA timezone name such as 'UTC', 'Asia/Tokyo', or 'America/New_York'."
                        ),
                    }
                },
                "required": ["tz"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "eval_math",
            "description": (
                "Evaluate a safe arithmetic expression supporting +, -, *, /, //, %, **, and "
                "parentheses."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "expression": {
                        "type": "string",
                        "description": "Arithmetic expression, e.g. '(1200 * 152.5) / 2'.",
                    }
                },
                "required": ["expression"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "lookup_kv",
            "description": (
                "Look up a string value by exact key from the local lab KV fixture store."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "key": {
                        "type": "string",
                        "description": "Exact key name to look up in the local KV store.",
                    }
                },
                "required": ["key"],
                "additionalProperties": False,
            },
        },
    },
)


def build_tool_registry(
    *,
    kv_store: Mapping[str, str] | None = None,
    now_utc: datetime | None = None,
) -> dict[str, Callable[..., str]]:
    """Build a name -> callable tool dispatch table with optional deterministic overrides."""

    def _get_current_time(tz: str = "UTC") -> str:
        return get_current_time(tz, now_utc=now_utc)

    def _lookup_kv(key: str) -> str:
        return lookup_kv(key, store=kv_store)

    return {
        "get_current_time": _get_current_time,
        "eval_math": eval_math,
        "lookup_kv": _lookup_kv,
    }


def dispatch_tool_call(
    name: str,
    raw_arguments: str,
    *,
    registry: Mapping[str, Callable[..., str]] | None = None,
) -> tuple[str, bool]:
    """Parse JSON arguments and invoke a registered tool, returning `(output_or_error, ok)`."""
    active_registry = registry if registry is not None else build_tool_registry()
    fn = active_registry.get(name)
    if fn is None:
        known = ", ".join(sorted(active_registry))
        return f"Error: unknown tool '{name}'. Available tools: {known}.", False

    stripped_args = raw_arguments.strip()
    if not stripped_args:
        parsed_args: Any = {}
    else:
        try:
            parsed_args = json.loads(stripped_args)
        except json.JSONDecodeError as exc:
            return f"Error: invalid JSON arguments for tool '{name}': {exc.msg}.", False

    if not isinstance(parsed_args, dict):
        return (
            f"Error: arguments for tool '{name}' must decode to a JSON object, "
            f"got {type(parsed_args).__name__}.",
            False,
        )

    try:
        result = fn(**parsed_args)
    except (TypeError, ValueError, KeyError, ZeroDivisionError, OverflowError) as exc:
        return f"Error executing tool '{name}': {exc}", False

    return str(result), True
