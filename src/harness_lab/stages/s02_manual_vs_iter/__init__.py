"""Stage 2 — Manual ReAct Loop vs. `Agent.iter()` & Structured Output."""

from __future__ import annotations

from harness_lab.stages.s02_manual_vs_iter.tools import (
    DEFAULT_KV_STORE,
    OPENAI_TOOL_SCHEMAS,
    build_tool_registry,
    dispatch_tool_call,
    eval_math,
    get_current_time,
    lookup_kv,
)
from harness_lab.stages.s02_manual_vs_iter.track_a_loop import (
    FinalAnswer,
    ManualLoopResult,
    StepTrace,
    StopReason,
    ToolCall,
    ToolCallStreamAssembler,
    ToolExecutionRecord,
    build_track_a_system_prompt,
    run_manual_loop,
    strip_json_code_fence,
    validate_structured_output,
)

__all__ = [
    "DEFAULT_KV_STORE",
    "FinalAnswer",
    "ManualLoopResult",
    "OPENAI_TOOL_SCHEMAS",
    "StepTrace",
    "StopReason",
    "ToolCall",
    "ToolCallStreamAssembler",
    "ToolExecutionRecord",
    "build_tool_registry",
    "build_track_a_system_prompt",
    "dispatch_tool_call",
    "eval_math",
    "get_current_time",
    "lookup_kv",
    "run_manual_loop",
    "strip_json_code_fence",
    "validate_structured_output",
]
