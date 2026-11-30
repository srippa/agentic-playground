"""Stage 3 Part 3.3 — Idiomatic PydanticAI v2 `WrapperToolset`, `LabDeps`, and HITL wiring."""

from __future__ import annotations

import json
import time
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Literal

from pydantic_ai import ModelRetry, RunContext
from pydantic_ai.toolsets import (
    AbstractToolset,
    ApprovalRequiredToolset,
    FunctionToolset,
    ToolsetTool,
    WrapperToolset,
)

from harness_lab.core.sandbox import SandboxViolationError
from harness_lab.tools.sandbox import (
    aquery_sandbox_db,
    eval_math,
    list_files,
    read_file,
    run_readonly_cmd,
    write_note,
)
from harness_lab.tools.truncation import (
    DEFAULT_MAX_IDENTICAL_CALLS,
    READ_ONLY_TOOLS,
    UNTRUSTED_OUTPUT_TOOLS,
    DoomLoopDetector,
    ToolPermission,
    TruncationPolicy,
    evaluate_tool_permission,
    frame_untrusted_output,
    truncate_tool_output,
)

AuditStatus = Literal["ok", "retry", "doom_loop_blocked"]


@dataclass(frozen=True, slots=True)
class ToolAuditEvent:
    """Telemetry record for one tool invocation passing through `GuardrailToolset`."""

    tool_name: str
    tool_call_id: str
    args: dict[str, Any]
    duration_ms: float
    status: AuditStatus
    truncated: bool = False
    original_chars: int = 0
    omitted_chars: int = 0
    spill_path: str | None = None
    framed: bool = False
    error: str | None = None


@dataclass(slots=True)
class LabDeps:
    """Per-run dependencies injected cleanly into Stage 3 tools via `RunContext[LabDeps]`."""

    sandbox_root: Path
    db_name: str = "sample_lab.db"
    truncation_policy: TruncationPolicy = field(default_factory=TruncationPolicy)
    frame_untrusted: bool = True
    cmd_timeout_s: float = 5.0
    audit_log: list[ToolAuditEvent] = field(default_factory=list)


def _as_model_retry(exc: Exception) -> ModelRetry:
    return ModelRetry(f"{type(exc).__name__}: {exc}")


def build_sandbox_function_toolset() -> FunctionToolset[LabDeps]:
    """Register the 6 Part 3.1 sandboxed tools into a PydanticAI `FunctionToolset[LabDeps]`."""
    toolset: FunctionToolset[LabDeps] = FunctionToolset()

    @toolset.tool(name="eval_math")
    def _eval_math(ctx: RunContext[LabDeps], expression: str) -> str:
        """Evaluate a safe arithmetic expression (+, -, *, /, //, %, **, parentheses).

        Args:
            expression: Arithmetic expression string, e.g. '(1200 * 152.5) / 2'.
        """
        del ctx
        try:
            return eval_math(expression)
        except ValueError as exc:
            raise _as_model_retry(exc) from exc

    @toolset.tool(name="list_files")
    def _list_files(ctx: RunContext[LabDeps], subdir: str = ".") -> list[str]:
        """List files and subdirectories inside `sandbox_data/`.

        Args:
            subdir: Relative directory path inside `sandbox_data/` (default '.').
        """
        try:
            return list_files(subdir, sandbox_root=ctx.deps.sandbox_root)
        except (SandboxViolationError, FileNotFoundError, ValueError) as exc:
            raise _as_model_retry(exc) from exc

    @toolset.tool(name="read_file")
    def _read_file(
        ctx: RunContext[LabDeps],
        path: str,
        start_line: int | None = None,
        end_line: int | None = None,
    ) -> str:
        """Read UTF-8 text (or 1-indexed inclusive line range) from `sandbox_data/`.

        Args:
            path: Relative file path inside `sandbox_data/`, e.g. 'logs/context_bomb.log'.
            start_line: Optional 1-indexed inclusive starting line number.
            end_line: Optional 1-indexed inclusive ending line number.
        """
        try:
            return read_file(
                path,
                start_line=start_line,
                end_line=end_line,
                sandbox_root=ctx.deps.sandbox_root,
            )
        except (SandboxViolationError, FileNotFoundError, ValueError) as exc:
            raise _as_model_retry(exc) from exc

    @toolset.tool(name="write_note")
    def _write_note(ctx: RunContext[LabDeps], filename: str, content: str) -> str:
        """Write UTF-8 text to a note file inside `sandbox_data/` (requires human approval).

        Args:
            filename: Relative file path inside `sandbox_data/`, e.g. 'notes/summary.md'.
            content: Full UTF-8 text content to write.
        """
        try:
            return write_note(filename, content, sandbox_root=ctx.deps.sandbox_root)
        except (SandboxViolationError, FileNotFoundError, ValueError) as exc:
            raise _as_model_retry(exc) from exc

    @toolset.tool(name="query_sandbox_db")
    async def _query_sandbox_db(
        ctx: RunContext[LabDeps],
        sql: str,
        max_rows: int = 50,
    ) -> dict[str, Any]:
        """Run a read-only SELECT or WITH query against the sandbox SQLite database.

        Args:
            sql: Single-statement SELECT or WITH SQL query (no writes, comments, or ';').
            max_rows: Maximum rows to return (1..500, default 50).
        """
        try:
            return await aquery_sandbox_db(
                sql,
                db_name=ctx.deps.db_name,
                max_rows=max_rows,
                sandbox_root=ctx.deps.sandbox_root,
            )
        except (SandboxViolationError, FileNotFoundError, ValueError) as exc:
            raise _as_model_retry(exc) from exc

    @toolset.tool(name="run_readonly_cmd")
    async def _run_readonly_cmd(
        ctx: RunContext[LabDeps],
        cmd: Literal["wc", "grep", "head", "ls"],
        args: list[str] | None = None,
    ) -> dict[str, Any]:
        """Run an allowlisted read-only command (`wc`, `grep`, `head`, `ls`) inside `sandbox_data/`.

        Args:
            cmd: Allowlisted command name ('wc', 'grep', 'head', or 'ls').
            args: Command flags and relative `sandbox_data/` file/directory arguments.
        """
        try:
            return await run_readonly_cmd(
                cmd,
                args=args,
                sandbox_root=ctx.deps.sandbox_root,
                timeout_s=ctx.deps.cmd_timeout_s,
            )
        except (SandboxViolationError, FileNotFoundError, ValueError, TimeoutError) as exc:
            raise _as_model_retry(exc) from exc

    return toolset


@dataclass
class GuardrailToolset(WrapperToolset[LabDeps]):
    """Composable `WrapperToolset` adding doom-loop blocking, truncation/spill, framing & audit."""

    max_identical_calls: int = DEFAULT_MAX_IDENTICAL_CALLS
    untrusted_tools: AbstractSet[str] = UNTRUSTED_OUTPUT_TOOLS
    _doom_detector: DoomLoopDetector = field(
        default_factory=lambda: DoomLoopDetector(DEFAULT_MAX_IDENTICAL_CALLS),
        repr=False,
    )

    async def for_run(self, ctx: RunContext[LabDeps]) -> AbstractToolset[LabDeps]:
        """Return a per-run copy with an isolated `DoomLoopDetector`."""
        new_wrapped = await self.wrapped.for_run(ctx)
        return replace(
            self,
            wrapped=new_wrapped,
            _doom_detector=DoomLoopDetector(self.max_identical_calls),
        )

    async def call_tool(
        self,
        name: str,
        tool_args: dict[str, Any],
        ctx: RunContext[LabDeps],
        tool: ToolsetTool[LabDeps],
    ) -> Any:
        call_id = ctx.tool_call_id or f"{name}_{len(ctx.deps.audit_log) + 1}"
        doom = self._doom_detector.record_call(name, tool_args)
        if doom.tripped:
            msg = doom.message or "Doom-loop guard triggered."
            ctx.deps.audit_log.append(
                ToolAuditEvent(
                    tool_name=name,
                    tool_call_id=call_id,
                    args=dict(tool_args),
                    duration_ms=0.0,
                    status="doom_loop_blocked",
                    error=msg,
                )
            )
            raise ModelRetry(msg)

        started = time.perf_counter()
        try:
            result = await super().call_tool(name, tool_args, ctx, tool)
        except ModelRetry as exc:
            elapsed_ms = (time.perf_counter() - started) * 1000.0
            ctx.deps.audit_log.append(
                ToolAuditEvent(
                    tool_name=name,
                    tool_call_id=call_id,
                    args=dict(tool_args),
                    duration_ms=elapsed_ms,
                    status="retry",
                    error=exc.message,
                )
            )
            raise

        elapsed_ms = (time.perf_counter() - started) * 1000.0
        raw_text = (
            result
            if isinstance(result, str)
            else json.dumps(result, ensure_ascii=False, sort_keys=True)
        )
        trunc = truncate_tool_output(
            raw_text,
            call_id=call_id,
            policy=ctx.deps.truncation_policy,
            sandbox_root=ctx.deps.sandbox_root,
        )

        output_text = trunc.text
        framed = False
        if ctx.deps.frame_untrusted and name in self.untrusted_tools:
            output_text = frame_untrusted_output(output_text, source=name)
            framed = True

        ctx.deps.audit_log.append(
            ToolAuditEvent(
                tool_name=name,
                tool_call_id=call_id,
                args=dict(tool_args),
                duration_ms=elapsed_ms,
                status="ok",
                truncated=trunc.truncated,
                original_chars=trunc.original_chars,
                omitted_chars=trunc.omitted_chars,
                spill_path=trunc.spill_path,
                framed=framed,
            )
        )
        if trunc.truncated or framed:
            return output_text
        return result


def build_guarded_toolset(
    inner: AbstractToolset[LabDeps] | None = None,
    *,
    max_identical_calls: int = DEFAULT_MAX_IDENTICAL_CALLS,
    read_only_tools: AbstractSet[str] = READ_ONLY_TOOLS,
    untrusted_tools: AbstractSet[str] = UNTRUSTED_OUTPUT_TOOLS,
) -> ApprovalRequiredToolset[LabDeps]:
    """Compose `ApprovalRequiredToolset(GuardrailToolset(inner))` cleanly for any toolset."""
    base = inner if inner is not None else build_sandbox_function_toolset()
    guarded = GuardrailToolset(
        wrapped=base,
        max_identical_calls=max_identical_calls,
        untrusted_tools=untrusted_tools,
    )
    return ApprovalRequiredToolset(
        wrapped=guarded,
        approval_required_func=lambda _ctx, tool_def, _args: (
            evaluate_tool_permission(tool_def.name, read_only_tools=read_only_tools)
            is ToolPermission.REQUIRES_APPROVAL
        ),
    )
