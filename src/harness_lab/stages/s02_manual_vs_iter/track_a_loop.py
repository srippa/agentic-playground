"""Stage 2 Part 2.1 — Track A manual ReAct loop & Pydantic schema retries (framework-free)."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from harness_lab.config import ModelProfile
from harness_lab.core.tracer import JsonlTraceWriter, WireTraceEvent
from harness_lab.core.wire_tap import create_wire_tap_client
from harness_lab.stages.s01_raw_vs_pydantic.track_a_raw import (
    SseChunkEvent,
    TokenUsage,
    extract_thinking,
    parse_sse_frame,
)
from harness_lab.stages.s02_manual_vs_iter.tools import (
    OPENAI_TOOL_SCHEMAS,
    build_tool_registry,
    dispatch_tool_call,
)

StopReason = Literal["completed", "output_retries_exhausted", "max_steps_exceeded"]


class FinalAnswer(BaseModel):
    """Default structured output schema for Stage 2 comparative runs."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    answer: str = Field(min_length=1)
    confidence: float = Field(ge=0.0, le=1.0)
    tools_used: list[str] = Field(default_factory=list)


class ToolCall(BaseModel):
    """Normalized OpenAI tool call emitted by an assistant response."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    arguments: str


class ToolExecutionRecord(BaseModel):
    """Outcome of executing one tool call and binding it to `tool_call_id`."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    tool_call_id: str = Field(min_length=1)
    tool_name: str = Field(min_length=1)
    arguments: str
    output: str
    ok: bool


class StepTrace(BaseModel):
    """Telemetry for a single iteration of Track A's manual ReAct `while` loop."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    step: int = Field(ge=1)
    finish_reason: str | None = None
    thinking: str = ""
    content: str = ""
    tool_calls: tuple[ToolCall, ...] = ()
    tool_results: tuple[ToolExecutionRecord, ...] = ()
    validation_error: str | None = None
    usage: TokenUsage | None = None


class ManualLoopResult(BaseModel):
    """Complete execution trace and validated output from `run_manual_loop`."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    profile: str
    model: str
    stream: bool
    stop_reason: StopReason
    output: BaseModel | None = None
    steps: tuple[StepTrace, ...] = ()
    messages: tuple[dict[str, Any], ...] = ()
    output_retries_used: int = Field(default=0, ge=0)
    last_validation_error: str | None = None
    total_usage: TokenUsage
    wire_events: tuple[WireTraceEvent, ...] = ()


class ToolCallStreamAssembler:
    """Reassembles streamed OpenAI `delta.tool_calls` JSON fragments keyed by `index`."""

    def __init__(self) -> None:
        self._slots: dict[int, dict[str, Any]] = {}

    def feed_delta(self, raw_tool_calls: Sequence[dict[str, Any]]) -> None:
        """Consume one `delta.tool_calls` array from an SSE chunk."""
        for item in raw_tool_calls:
            if not isinstance(item, dict):
                continue
            raw_index = item.get("index", 0)
            index = raw_index if isinstance(raw_index, int) and raw_index >= 0 else 0
            slot = self._slots.setdefault(
                index,
                {"id": "", "name": "", "arguments": []},
            )

            call_id = item.get("id")
            if isinstance(call_id, str) and call_id:
                slot["id"] = call_id

            function = item.get("function")
            if isinstance(function, dict):
                fn_name = function.get("name")
                if isinstance(fn_name, str) and fn_name:
                    # Streaming servers send the function name on the first chunk (or repeat it);
                    # overwrite instead of concatenating unless it only arrived once.
                    slot["name"] = fn_name if not slot["name"] else slot["name"]
                fn_args = function.get("arguments")
                if isinstance(fn_args, str) and fn_args:
                    slot["arguments"].append(fn_args)

    def finalize(self) -> tuple[ToolCall, ...]:
        """Materialize assembled tool calls ordered by stream `index`."""
        calls: list[ToolCall] = []
        for index in sorted(self._slots):
            slot = self._slots[index]
            call_id = slot["id"] or f"call_{index}"
            fn_name = slot["name"]
            if not fn_name:
                continue
            calls.append(
                ToolCall(
                    id=call_id,
                    name=fn_name,
                    arguments="".join(slot["arguments"]),
                )
            )
        return tuple(calls)


def strip_json_code_fence(text: str) -> str:
    """Strip an outer Markdown ```json ... ``` or ``` ... ``` fence if present."""
    stripped = text.strip()
    if not stripped.startswith("```") or not stripped.endswith("```"):
        return stripped
    lines = stripped.splitlines()
    if len(lines) >= 2 and lines[0].startswith("```") and lines[-1].strip() == "```":
        return "\n".join(lines[1:-1]).strip()
    return stripped


def validate_structured_output[OutputT: BaseModel](
    raw_text: str,
    output_model: type[OutputT],
) -> tuple[OutputT | None, str | None]:
    """Validate assistant text as JSON matching `output_model`, returning `(obj, err_str)`."""
    candidate = strip_json_code_fence(raw_text)
    try:
        validated = output_model.model_validate_json(candidate)
    except ValidationError as exc:
        return None, str(exc)
    return validated, None


def build_track_a_system_prompt(
    output_model: type[BaseModel],
    base_instructions: str | None = None,
) -> str:
    """Build Track A system instructions embedding the target JSON schema."""
    header = (
        base_instructions.strip()
        if base_instructions is not None and base_instructions.strip()
        else (
            "You are a precise analytical assistant. Use the provided tools whenever facts, "
            "timezones, or arithmetic calculations are required."
        )
    )
    schema_json = json.dumps(output_model.model_json_schema(), indent=2)
    return (
        f"{header}\n\n"
        f"When you are ready to give your final answer (no further tool calls needed), "
        f"respond ONLY with a valid JSON object matching this schema for {output_model.__name__}:\n"
        f"{schema_json}"
    )


def _extract_reasoning_field(obj: dict[str, Any]) -> str:
    for key in ("reasoning_content", "reasoning"):
        val = obj.get(key)
        if isinstance(val, str) and val:
            return val
    return ""


def _parse_usage_dict(raw_usage: Any) -> TokenUsage | None:
    if not isinstance(raw_usage, dict):
        return None

    def _first_int(*candidates: Any) -> int | None:
        for val in candidates:
            if isinstance(val, int) and not isinstance(val, bool):
                return val
        return None

    prompt_details = raw_usage.get("prompt_tokens_details")
    prompt_dict = prompt_details if isinstance(prompt_details, dict) else {}
    completion_details = raw_usage.get("completion_tokens_details")
    completion_dict = completion_details if isinstance(completion_details, dict) else {}

    return TokenUsage(
        prompt_tokens=_first_int(raw_usage.get("prompt_tokens")),
        completion_tokens=_first_int(raw_usage.get("completion_tokens")),
        total_tokens=_first_int(raw_usage.get("total_tokens")),
        cached_tokens=_first_int(
            prompt_dict.get("cached_tokens"),
            raw_usage.get("prompt_cache_hit_tokens"),
            raw_usage.get("cache_read_input_tokens"),
        ),
        cache_write_tokens=_first_int(
            prompt_dict.get("cache_write_tokens"),
            raw_usage.get("cache_creation_input_tokens"),
        ),
        reasoning_tokens=_first_int(completion_dict.get("reasoning_tokens")),
    )


def _parse_non_stream_tool_calls(raw_tool_calls: Any) -> tuple[ToolCall, ...]:
    if not isinstance(raw_tool_calls, list):
        return ()
    parsed: list[ToolCall] = []
    for idx, item in enumerate(raw_tool_calls):
        if not isinstance(item, dict):
            continue
        function = item.get("function")
        if not isinstance(function, dict):
            continue
        name = function.get("name")
        if not isinstance(name, str) or not name:
            continue
        raw_args = function.get("arguments", "")
        if isinstance(raw_args, dict):
            args_str = json.dumps(raw_args)
        elif isinstance(raw_args, str):
            args_str = raw_args
        else:
            args_str = str(raw_args)
        call_id = item.get("id")
        resolved_id = call_id if isinstance(call_id, str) and call_id else f"call_{idx}"
        parsed.append(ToolCall(id=resolved_id, name=name, arguments=args_str))
    return tuple(parsed)


class _SseLineBuffer:
    """Minimal line-oriented SSE framer delegating `data:` decoding to `parse_sse_frame`."""

    def __init__(self) -> None:
        self._data_lines: list[str] = []
        self._next_index = 0
        self.done = False

    def feed_line(self, raw_line: str) -> SseChunkEvent | None:
        if self.done:
            return None
        line = raw_line.rstrip("\r\n")
        if line == "":
            return self.flush()
        if line.startswith(":"):
            return None
        if ":" in line:
            field, rest = line.split(":", 1)
            value = rest[1:] if rest.startswith(" ") else rest
        else:
            field, value = line, ""
        if field == "data":
            self._data_lines.append(value)
        return None

    def flush(self) -> SseChunkEvent | None:
        if self.done or not self._data_lines:
            self._data_lines.clear()
            return None
        buffered = self._data_lines
        self._data_lines = []
        event = parse_sse_frame(buffered, index=self._next_index)
        if event is not None:
            self._next_index += 1
            if event.is_done:
                self.done = True
        return event


def _sum_optional_ints(values: Sequence[int | None]) -> int | None:
    present = [v for v in values if v is not None]
    return sum(present) if present else None


def _aggregate_usage(steps: Sequence[StepTrace]) -> TokenUsage:
    usages = [step.usage for step in steps if step.usage is not None]
    if not usages:
        return TokenUsage()
    return TokenUsage(
        prompt_tokens=_sum_optional_ints([u.prompt_tokens for u in usages]),
        completion_tokens=_sum_optional_ints([u.completion_tokens for u in usages]),
        total_tokens=_sum_optional_ints([u.total_tokens for u in usages]),
        cached_tokens=_sum_optional_ints([u.cached_tokens for u in usages]),
        cache_write_tokens=_sum_optional_ints([u.cache_write_tokens for u in usages]),
        reasoning_tokens=_sum_optional_ints([u.reasoning_tokens for u in usages]),
    )


async def _send_single_turn(
    client: httpx.AsyncClient,
    payload: dict[str, Any],
    headers: dict[str, str],
    *,
    stream: bool,
    on_delta: Callable[[SseChunkEvent], None] | None,
    open_think_tag: str,
    close_think_tag: str,
) -> tuple[str, str, str | None, tuple[ToolCall, ...], TokenUsage | None]:
    raw_content = ""
    native_reasoning = ""
    finish_reason: str | None = None
    tool_calls: tuple[ToolCall, ...] = ()
    usage: TokenUsage | None = None

    if not stream:
        resp = await client.post("/chat/completions", json=payload, headers=headers)
        resp.raise_for_status()
        body = resp.json()
        if not isinstance(body, dict):
            raise ValueError("Expected JSON object response from /chat/completions.")
        choices = body.get("choices")
        if isinstance(choices, list) and choices and isinstance(choices[0], dict):
            choice = choices[0]
            raw_finish = choice.get("finish_reason")
            finish_reason = raw_finish if isinstance(raw_finish, str) else None
            message = choice.get("message")
            if isinstance(message, dict):
                msg_content = message.get("content")
                if isinstance(msg_content, str):
                    raw_content = msg_content
                native_reasoning = _extract_reasoning_field(message)
                tool_calls = _parse_non_stream_tool_calls(message.get("tool_calls"))
        usage = _parse_usage_dict(body.get("usage"))
    else:
        content_parts: list[str] = []
        reasoning_parts: list[str] = []
        assembler = ToolCallStreamAssembler()
        framer = _SseLineBuffer()

        def _consume_event(event: SseChunkEvent) -> None:
            nonlocal finish_reason, usage
            if event.delta_content:
                content_parts.append(event.delta_content)
            if event.delta_reasoning:
                reasoning_parts.append(event.delta_reasoning)
            if event.finish_reason is not None:
                finish_reason = event.finish_reason
            if event.usage is not None:
                usage = event.usage
            if event.raw_json is not None:
                choices = event.raw_json.get("choices")
                if isinstance(choices, list) and choices and isinstance(choices[0], dict):
                    delta = choices[0].get("delta")
                    if isinstance(delta, dict):
                        raw_tcs = delta.get("tool_calls")
                        if isinstance(raw_tcs, list):
                            assembler.feed_delta(raw_tcs)
            if on_delta is not None:
                on_delta(event)

        async with client.stream(
            "POST",
            "/chat/completions",
            json=payload,
            headers=headers,
        ) as resp:
            if resp.status_code >= 400:
                await resp.aread()
                resp.raise_for_status()
            async for line in resp.aiter_lines():
                event = framer.feed_line(line)
                if event is None:
                    continue
                _consume_event(event)
                if event.is_done:
                    break
            if not framer.done:
                trailing = framer.flush()
                if trailing is not None:
                    _consume_event(trailing)

        raw_content = "".join(content_parts)
        native_reasoning = "".join(reasoning_parts)
        tool_calls = assembler.finalize()

    extracted_think, clean_content = extract_thinking(
        raw_content,
        open_tag=open_think_tag,
        close_tag=close_think_tag,
    )
    thinking_parts = [p for p in (native_reasoning.strip(), extracted_think) if p]
    return "\n\n".join(thinking_parts), clean_content, finish_reason, tool_calls, usage


async def run_manual_loop(
    profile: ModelProfile,
    prompt: str,
    *,
    output_model: type[BaseModel] = FinalAnswer,
    base_instructions: str | None = None,
    tools: Sequence[dict[str, Any]] = OPENAI_TOOL_SCHEMAS,
    tool_registry: Mapping[str, Callable[..., str]] | None = None,
    max_steps: int = 5,
    max_output_retries: int = 2,
    stream: bool = False,
    temperature: float | None = None,
    max_tokens: int | None = None,
    reasoning_effort: str | None = None,
    include_stream_usage: bool = True,
    api_key: str | None = None,
    timeout: float = 60.0,
    trace_path: Path | str | None = None,
    writer: JsonlTraceWriter | None = None,
    run_id: str | None = None,
    inner_transport: httpx.AsyncBaseTransport | None = None,
    on_delta: Callable[[SseChunkEvent], None] | None = None,
    on_step: Callable[[StepTrace], None] | None = None,
    open_think_tag: str = "<think>",
    close_think_tag: str = "</think>",
) -> ManualLoopResult:
    """Execute Track A's manual tool-call & schema-retry `while` loop over `/chat/completions`."""
    if profile.api_style != "openai_compat":
        raise ValueError(
            f"Profile '{profile.name}' uses api_style='{profile.api_style}'; "
            "Track A /v1/chat/completions requires 'openai_compat'."
        )
    if max_steps < 1:
        raise ValueError("max_steps must be >= 1.")
    if max_output_retries < 0:
        raise ValueError("max_output_retries must be >= 0.")
    if not prompt.strip():
        raise ValueError("prompt must be non-empty.")

    resolved_key = api_key if api_key is not None else profile.api_key_placeholder()
    headers = {"Authorization": f"Bearer {resolved_key}"}
    active_registry = tool_registry if tool_registry is not None else build_tool_registry()

    messages: list[dict[str, Any]] = [
        {"role": "system", "content": build_track_a_system_prompt(output_model, base_instructions)},
        {"role": "user", "content": prompt},
    ]
    steps: list[StepTrace] = []
    output_retries_used = 0
    last_validation_error: str | None = None

    client, tap = create_wire_tap_client(
        base_url=profile.base_url.rstrip("/"),
        trace_path=trace_path,
        writer=writer,
        run_id=run_id,
        inner_transport=inner_transport,
        timeout=timeout,
    )

    async with client:
        for step_num in range(1, max_steps + 1):
            payload: dict[str, Any] = {
                "model": profile.model,
                "messages": list(messages),
                "temperature": profile.temperature if temperature is None else temperature,
                "stream": stream,
            }
            if tools:
                payload["tools"] = list(tools)
            if max_tokens is not None:
                payload["max_tokens"] = max_tokens
            if reasoning_effort is not None:
                payload["reasoning_effort"] = reasoning_effort
            if stream and include_stream_usage:
                payload["stream_options"] = {"include_usage": True}

            thinking, clean_content, finish_reason, tool_calls, usage = await _send_single_turn(
                client,
                payload,
                headers,
                stream=stream,
                on_delta=on_delta,
                open_think_tag=open_think_tag,
                close_think_tag=close_think_tag,
            )

            if tool_calls:
                messages.append(
                    {
                        "role": "assistant",
                        "content": clean_content if clean_content else None,
                        "tool_calls": [
                            {
                                "id": tc.id,
                                "type": "function",
                                "function": {"name": tc.name, "arguments": tc.arguments},
                            }
                            for tc in tool_calls
                        ],
                    }
                )
                exec_records: list[ToolExecutionRecord] = []
                for tc in tool_calls:
                    output_text, ok = dispatch_tool_call(
                        tc.name,
                        tc.arguments,
                        registry=active_registry,
                    )
                    exec_records.append(
                        ToolExecutionRecord(
                            tool_call_id=tc.id,
                            tool_name=tc.name,
                            arguments=tc.arguments,
                            output=output_text,
                            ok=ok,
                        )
                    )
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": tc.id,
                            "content": output_text,
                        }
                    )

                step_trace = StepTrace(
                    step=step_num,
                    finish_reason=finish_reason,
                    thinking=thinking,
                    content=clean_content,
                    tool_calls=tool_calls,
                    tool_results=tuple(exec_records),
                    usage=usage,
                )
                steps.append(step_trace)
                if on_step is not None:
                    on_step(step_trace)
                continue

            messages.append({"role": "assistant", "content": clean_content})
            validated, validation_err = validate_structured_output(clean_content, output_model)
            if validated is not None:
                step_trace = StepTrace(
                    step=step_num,
                    finish_reason=finish_reason,
                    thinking=thinking,
                    content=clean_content,
                    usage=usage,
                )
                steps.append(step_trace)
                if on_step is not None:
                    on_step(step_trace)
                return ManualLoopResult(
                    profile=profile.name,
                    model=profile.model,
                    stream=stream,
                    stop_reason="completed",
                    output=validated,
                    steps=tuple(steps),
                    messages=tuple(messages),
                    output_retries_used=output_retries_used,
                    last_validation_error=None,
                    total_usage=_aggregate_usage(steps),
                    wire_events=tuple(tap.events),
                )

            last_validation_error = validation_err
            step_trace = StepTrace(
                step=step_num,
                finish_reason=finish_reason,
                thinking=thinking,
                content=clean_content,
                validation_error=validation_err,
                usage=usage,
            )
            steps.append(step_trace)
            if on_step is not None:
                on_step(step_trace)

            if output_retries_used >= max_output_retries:
                return ManualLoopResult(
                    profile=profile.name,
                    model=profile.model,
                    stream=stream,
                    stop_reason="output_retries_exhausted",
                    output=None,
                    steps=tuple(steps),
                    messages=tuple(messages),
                    output_retries_used=output_retries_used,
                    last_validation_error=last_validation_error,
                    total_usage=_aggregate_usage(steps),
                    wire_events=tuple(tap.events),
                )

            output_retries_used += 1
            messages.append(
                {
                    "role": "user",
                    "content": (
                        f"Your previous response failed JSON schema validation for "
                        f"{output_model.__name__}:\n{validation_err}\n\n"
                        "Please respond ONLY with a valid JSON object matching the required schema."
                    ),
                }
            )

    return ManualLoopResult(
        profile=profile.name,
        model=profile.model,
        stream=stream,
        stop_reason="max_steps_exceeded",
        output=None,
        steps=tuple(steps),
        messages=tuple(messages),
        output_retries_used=output_retries_used,
        last_validation_error=last_validation_error,
        total_usage=_aggregate_usage(steps),
        wire_events=tuple(tap.events),
    )
