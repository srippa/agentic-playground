"""Stage 2 Part 2.2 — Track B `Agent.iter()`, typed `output_type`, and `AbstractCapability`."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from pydantic_ai import (
    Agent,
    AgentRetries,
    ModelMessage,
    ModelRequestContext,
    ModelResponse,
    ModelRetry,
    NativeOutput,
    PromptedOutput,
    RunContext,
    ToolCallPart,
    ToolDefinition,
    ToolOutput,
    UsageLimits,
)
from pydantic_ai.capabilities import (
    AbstractCapability,
    OutputContext,
    RawOutput,
    ValidatedToolArgs,
)
from pydantic_ai.exceptions import UnexpectedModelBehavior, UsageLimitExceeded
from pydantic_ai.models import Model
from pydantic_ai.models.openai import OpenAIChatModelSettings
from pydantic_ai.settings import ModelSettings
from pydantic_ai.usage import RunUsage

from harness_lab.config import ModelProfile
from harness_lab.core.tracer import JsonlTraceWriter, WireTraceEvent
from harness_lab.core.wire_tap import create_wire_tap_client
from harness_lab.stages.s01_raw_vs_pydantic.track_b_pydantic import (
    MessageTurnSummary,
    PydanticUsageSummary,
    ReasoningEffort,
    build_pydantic_model,
    summarize_messages,
)
from harness_lab.stages.s02_manual_vs_iter.tools import eval_math, get_current_time, lookup_kv
from harness_lab.stages.s02_manual_vs_iter.track_a_loop import FinalAnswer

OutputMode = Literal["tool", "native", "prompted"]
NodeKind = Literal["UserPromptNode", "ModelRequestNode", "CallToolsNode", "End"]
TrackBStopReason = Literal[
    "completed",
    "output_retries_exhausted",
    "usage_limit_exceeded",
    "aborted",
]
StepAction = Literal["continue", "abort"]


class NodeTrace(BaseModel):
    """Telemetry captured for a single graph node yielded by `Agent.iter()`."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    index: int = Field(ge=1)
    node_type: NodeKind
    detail: str = ""
    tool_calls: tuple[str, ...] = ()
    stream_event_kinds: tuple[str, ...] = ()


class CapabilityEvent(BaseModel):
    """Lifecycle hook event recorded by `HarnessObserverCapability`."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    hook: str
    run_step: int = Field(default=0, ge=0)
    detail: str = ""


class PydanticIterResult(BaseModel):
    """Complete execution trace, capability log, and validated output from Track B."""

    model_config = ConfigDict(frozen=True, extra="forbid", arbitrary_types_allowed=True)

    profile: str
    model: str
    stream: bool
    output_mode: OutputMode
    stop_reason: TrackBStopReason
    output: BaseModel | None = None
    error: str | None = None
    nodes: tuple[NodeTrace, ...] = ()
    capability_events: tuple[CapabilityEvent, ...] = ()
    usage: PydanticUsageSummary
    message_tree: tuple[MessageTurnSummary, ...] = ()
    all_messages: tuple[ModelMessage, ...] = ()
    safe_history: tuple[ModelMessage, ...] = ()
    wire_events: tuple[WireTraceEvent, ...] = ()


@dataclass
class HarnessObserverCapability(AbstractCapability[None]):
    """Per-run isolated capability recording model, tool, and output validation hooks."""

    events: list[CapabilityEvent] = field(default_factory=list)
    event_sink: Callable[[CapabilityEvent], None] | None = None

    async def for_run(self, ctx: RunContext[None]) -> HarnessObserverCapability:
        """Return a fresh capability instance per run for state isolation."""
        return HarnessObserverCapability(events=[], event_sink=self.event_sink)

    def _record(self, hook: str, run_step: int, detail: str) -> None:
        event = CapabilityEvent(hook=hook, run_step=run_step, detail=detail)
        self.events.append(event)
        if self.event_sink is not None:
            self.event_sink(event)

    async def before_model_request(
        self,
        ctx: RunContext[None],
        request_context: ModelRequestContext,
    ) -> ModelRequestContext:
        self._record(
            "before_model_request",
            ctx.run_step,
            f"messages={len(request_context.messages)}",
        )
        return request_context

    async def after_model_request(
        self,
        ctx: RunContext[None],
        *,
        request_context: ModelRequestContext,
        response: ModelResponse,
    ) -> ModelResponse:
        part_kinds = [part.part_kind for part in response.parts]
        self._record(
            "after_model_request",
            ctx.run_step,
            f"parts={part_kinds}",
        )
        return response

    async def before_tool_execute(
        self,
        ctx: RunContext[None],
        *,
        call: ToolCallPart,
        tool_def: ToolDefinition,
        args: ValidatedToolArgs,
    ) -> ValidatedToolArgs:
        self._record(
            "before_tool_execute",
            ctx.run_step,
            f"{call.tool_name}({call.tool_call_id})",
        )
        return args

    async def after_tool_execute(
        self,
        ctx: RunContext[None],
        *,
        call: ToolCallPart,
        tool_def: ToolDefinition,
        args: ValidatedToolArgs,
        result: Any,
    ) -> Any:
        preview = str(result)[:80]
        self._record(
            "after_tool_execute",
            ctx.run_step,
            f"{call.tool_name}({call.tool_call_id}) -> {preview}",
        )
        return result

    async def on_output_validate_error(
        self,
        ctx: RunContext[None],
        *,
        output_context: OutputContext,
        output: RawOutput,
        error: ValidationError | ModelRetry,
    ) -> Any:
        self._record(
            "on_output_validate_error",
            ctx.run_step,
            str(error)[:200],
        )
        raise error

    async def after_output_validate(
        self,
        ctx: RunContext[None],
        *,
        output_context: OutputContext,
        output: Any,
    ) -> Any:
        self._record(
            "after_output_validate",
            ctx.run_step,
            type(output).__name__,
        )
        return output


def wrap_output_type(
    output_model: type[BaseModel],
    output_mode: OutputMode,
) -> ToolOutput[Any] | NativeOutput[Any] | PromptedOutput[Any]:
    """Wrap `output_model` in PydanticAI's `ToolOutput`, `NativeOutput`, or `PromptedOutput`."""
    if output_mode == "tool":
        return ToolOutput(output_model)
    if output_mode == "native":
        return NativeOutput(output_model)
    if output_mode == "prompted":
        return PromptedOutput(output_model)
    raise ValueError(f"Unsupported output_mode '{output_mode}'.")


def sanitize_history_for_resume(
    messages: Sequence[ModelMessage],
) -> tuple[ModelMessage, ...]:
    """Drop a trailing `ModelResponse` with unanswered `ToolCallPart`s after an abort."""
    if not messages:
        return ()
    last = messages[-1]
    if isinstance(last, ModelResponse) and any(
        isinstance(part, ToolCallPart) for part in last.parts
    ):
        return tuple(messages[:-1])
    return tuple(messages)


def build_stage2_agent(
    model: Model,
    *,
    output_model: type[BaseModel] = FinalAnswer,
    output_mode: OutputMode = "tool",
    instructions: str | None = None,
    max_output_retries: int = 2,
    capabilities: Sequence[AbstractCapability[None]] = (),
    kv_store: Mapping[str, str] | None = None,
    now_utc: datetime | None = None,
) -> Agent[None, Any]:
    """Construct the Track B PydanticAI `Agent` sharing Stage 2's 3 deterministic tools."""
    resolved_instructions = (
        instructions.strip()
        if instructions is not None and instructions.strip()
        else (
            "You are a precise analytical assistant. Use the provided tools whenever facts, "
            "timezones, or arithmetic calculations are required."
        )
    )
    agent: Agent[None, Any] = Agent(
        model,
        instructions=resolved_instructions,
        output_type=wrap_output_type(output_model, output_mode),
        retries=AgentRetries(output=max_output_retries, tools=2),
        capabilities=list(capabilities),
        defer_model_check=True,
    )

    @agent.tool_plain(name="get_current_time", retries=2)
    def tool_get_current_time(tz: str) -> str:
        """Get the current ISO-8601 timestamp in a valid IANA timezone.

        Args:
            tz: IANA timezone name such as 'UTC', 'Asia/Tokyo', or 'America/New_York'.
        """
        try:
            return get_current_time(tz, now_utc=now_utc)
        except ValueError as exc:
            raise ModelRetry(str(exc)) from exc

    @agent.tool_plain(name="eval_math", retries=2)
    def tool_eval_math(expression: str) -> str:
        """Evaluate a safe arithmetic expression supporting +, -, *, /, //, %, **, and parens.

        Args:
            expression: Arithmetic expression, e.g. '(1200 * 152.5) / 2'.
        """
        try:
            return eval_math(expression)
        except (ValueError, ZeroDivisionError, OverflowError) as exc:
            raise ModelRetry(str(exc)) from exc

    @agent.tool_plain(name="lookup_kv", retries=2)
    def tool_lookup_kv(key: str) -> str:
        """Look up a string value by exact key from the local lab KV fixture store.

        Args:
            key: Exact key name to look up in the local KV store.
        """
        try:
            return lookup_kv(key, store=kv_store)
        except (ValueError, KeyError) as exc:
            raise ModelRetry(str(exc)) from exc

    return agent


def _summarize_usage(raw_usage: RunUsage) -> PydanticUsageSummary:
    return PydanticUsageSummary(
        input_tokens=raw_usage.input_tokens,
        output_tokens=raw_usage.output_tokens,
        cache_read_tokens=raw_usage.cache_read_tokens,
        cache_write_tokens=raw_usage.cache_write_tokens,
        output_reasoning_tokens=raw_usage.output_reasoning_tokens,
        requests=raw_usage.requests,
    )


def _build_node_preview(index: int, node: Any) -> NodeTrace:
    if Agent.is_user_prompt_node(node):
        return NodeTrace(
            index=index,
            node_type="UserPromptNode",
            detail=f"prompt_len={len(str(node.user_prompt))}",
        )
    if Agent.is_model_request_node(node):
        return NodeTrace(
            index=index,
            node_type="ModelRequestNode",
            detail=f"request_parts={len(node.request.parts)}",
        )
    if Agent.is_call_tools_node(node):
        calls = tuple(
            part.tool_name for part in node.model_response.parts if isinstance(part, ToolCallPart)
        )
        part_kinds = [part.part_kind for part in node.model_response.parts]
        return NodeTrace(
            index=index,
            node_type="CallToolsNode",
            detail=f"parts={part_kinds}",
            tool_calls=calls,
        )
    if Agent.is_end_node(node):
        return NodeTrace(
            index=index,
            node_type="End",
            detail=type(node.data.output).__name__,
        )
    raise TypeError(f"Unexpected Agent.iter() node type: {type(node).__name__}")


def _build_settings(
    profile: ModelProfile,
    *,
    temperature: float | None,
    max_tokens: int | None,
    reasoning_effort: ReasoningEffort | None,
    include_openai_settings: bool,
) -> ModelSettings:
    resolved_temp = profile.temperature if temperature is None else temperature
    if include_openai_settings:
        settings: OpenAIChatModelSettings = {"temperature": resolved_temp}
        if max_tokens is not None:
            settings["max_tokens"] = max_tokens
        if reasoning_effort is not None:
            settings["openai_reasoning_effort"] = reasoning_effort
        return settings

    generic: ModelSettings = {"temperature": resolved_temp}
    if max_tokens is not None:
        generic["max_tokens"] = max_tokens
    return generic


async def run_pydantic_iter(
    profile: ModelProfile,
    prompt: str,
    *,
    output_model: type[BaseModel] = FinalAnswer,
    output_mode: OutputMode = "tool",
    instructions: str | None = None,
    max_steps: int = 5,
    tool_calls_limit: int | None = None,
    max_output_retries: int = 2,
    stream: bool = False,
    temperature: float | None = None,
    max_tokens: int | None = None,
    reasoning_effort: ReasoningEffort | None = None,
    api_key: str | None = None,
    timeout: float = 60.0,
    trace_path: Path | str | None = None,
    writer: JsonlTraceWriter | None = None,
    run_id: str | None = None,
    inner_transport: httpx.AsyncBaseTransport | None = None,
    model_override: Model | None = None,
    extra_capabilities: Sequence[AbstractCapability[None]] = (),
    kv_store: Mapping[str, str] | None = None,
    now_utc: datetime | None = None,
    on_node: Callable[[NodeTrace], None] | None = None,
    on_capability_event: Callable[[CapabilityEvent], None] | None = None,
    on_stream_event: Callable[[Any], None] | None = None,
    step_hook: Callable[[NodeTrace, Any], StepAction] | None = None,
    open_think_tag: str = "<think>",
    close_think_tag: str = "</think>",
) -> PydanticIterResult:
    """Execute Track B's explicit `Agent.iter()` state machine with wire tap & capabilities."""
    if max_steps < 1:
        raise ValueError("max_steps must be >= 1.")
    if max_output_retries < 0:
        raise ValueError("max_output_retries must be >= 0.")
    if not prompt.strip():
        raise ValueError("prompt must be non-empty.")

    collected_cap_events: list[CapabilityEvent] = []

    def _forward_cap_event(event: CapabilityEvent) -> None:
        collected_cap_events.append(event)
        if on_capability_event is not None:
            on_capability_event(event)

    observer = HarnessObserverCapability(event_sink=_forward_cap_event)
    capabilities: list[AbstractCapability[None]] = [observer, *extra_capabilities]

    async def _drive_with_model(
        model: Model,
        *,
        include_openai_settings: bool,
    ) -> tuple[
        TrackBStopReason,
        BaseModel | None,
        str | None,
        tuple[NodeTrace, ...],
        PydanticUsageSummary,
        tuple[ModelMessage, ...],
    ]:
        agent = build_stage2_agent(
            model,
            output_model=output_model,
            output_mode=output_mode,
            instructions=instructions,
            max_output_retries=max_output_retries,
            capabilities=capabilities,
            kv_store=kv_store,
            now_utc=now_utc,
        )
        limits = UsageLimits(request_limit=max_steps, tool_calls_limit=tool_calls_limit)
        settings = _build_settings(
            profile,
            temperature=temperature,
            max_tokens=max_tokens,
            reasoning_effort=reasoning_effort,
            include_openai_settings=include_openai_settings,
        )

        nodes: list[NodeTrace] = []
        stop_reason: TrackBStopReason = "completed"
        output_obj: BaseModel | None = None
        error_msg: str | None = None
        all_messages: tuple[ModelMessage, ...] = ()
        usage_summary = PydanticUsageSummary()

        async with agent.iter(prompt, usage_limits=limits, model_settings=settings) as run:
            try:
                async for node in run:
                    preview = _build_node_preview(len(nodes) + 1, node)
                    if step_hook is not None and step_hook(preview, run) == "abort":
                        aborted_trace = preview.model_copy(
                            update={"detail": f"{preview.detail} [aborted]".strip()}
                        )
                        nodes.append(aborted_trace)
                        if on_node is not None:
                            on_node(aborted_trace)
                        stop_reason = "aborted"
                        break

                    stream_kinds: list[str] = []
                    if stream and (
                        Agent.is_model_request_node(node) or Agent.is_call_tools_node(node)
                    ):
                        async with node.stream(run.ctx) as stream_ctx:
                            async for ev in stream_ctx:
                                stream_kinds.append(type(ev).__name__)
                                if on_stream_event is not None:
                                    on_stream_event(ev)

                    final_trace = preview.model_copy(
                        update={"stream_event_kinds": tuple(stream_kinds)}
                    )
                    nodes.append(final_trace)
                    if on_node is not None:
                        on_node(final_trace)
            except UsageLimitExceeded as exc:
                stop_reason = "usage_limit_exceeded"
                error_msg = str(exc)
            except UnexpectedModelBehavior as exc:
                stop_reason = "output_retries_exhausted"
                error_msg = str(exc)
            else:
                if stop_reason == "completed" and run.result is not None:
                    result_output = run.result.output
                    if isinstance(result_output, BaseModel):
                        output_obj = result_output

            all_messages = tuple(run.all_messages())
            usage_summary = _summarize_usage(run.usage)

        return stop_reason, output_obj, error_msg, tuple(nodes), usage_summary, all_messages

    if model_override is not None:
        stop_reason, output_obj, error_msg, nodes, usage_summary, all_messages = (
            await _drive_with_model(model_override, include_openai_settings=False)
        )
        wire_events: tuple[WireTraceEvent, ...] = ()
        resolved_model_name = str(model_override.model_name)
    else:
        client, tap = create_wire_tap_client(
            trace_path=trace_path,
            writer=writer,
            run_id=run_id,
            inner_transport=inner_transport,
            timeout=timeout,
        )
        async with client:
            model = build_pydantic_model(
                profile,
                http_client=client,
                api_key=api_key,
                open_think_tag=open_think_tag,
                close_think_tag=close_think_tag,
            )
            stop_reason, output_obj, error_msg, nodes, usage_summary, all_messages = (
                await _drive_with_model(model, include_openai_settings=True)
            )
        wire_events = tuple(tap.events)
        resolved_model_name = profile.model

    return PydanticIterResult(
        profile=profile.name,
        model=resolved_model_name,
        stream=stream,
        output_mode=output_mode,
        stop_reason=stop_reason,
        output=output_obj,
        error=error_msg,
        nodes=nodes,
        capability_events=tuple(collected_cap_events),
        usage=usage_summary,
        message_tree=summarize_messages(all_messages),
        all_messages=all_messages,
        safe_history=sanitize_history_for_resume(all_messages),
        wire_events=wire_events,
    )
