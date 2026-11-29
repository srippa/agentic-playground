"""Stage 2 Part 2.3 — Trace comparator, interactive `--step` debugger & stress harness."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import httpx
from pydantic import BaseModel, ConfigDict
from rich.console import Console
from rich.markup import escape
from rich.panel import Panel
from rich.syntax import Syntax
from rich.table import Table

from harness_lab.config import LabConfig, ModelProfile
from harness_lab.core.tracer import JsonlTraceWriter, WireTraceEvent, read_trace_events
from harness_lab.stages.s01_raw_vs_pydantic.track_a_raw import (
    format_raw_json,
    parse_sse_lines,
)
from harness_lab.stages.s01_raw_vs_pydantic.track_b_pydantic import (
    ReasoningEffort,
    summarize_messages,
)
from harness_lab.stages.s02_manual_vs_iter.track_a_loop import (
    FinalAnswer,
    ManualLoopResult,
    ToolCallStreamAssembler,
    run_manual_loop,
)
from harness_lab.stages.s02_manual_vs_iter.track_b_iter import (
    NodeTrace,
    OutputMode,
    PydanticIterResult,
    StepAction,
    run_pydantic_iter,
)

Stage2Mode = Literal["both", "manual", "pydantic"]
Stage2Scenario = Literal["multi-hop", "self-correct", "chaos"]

DEFAULT_STAGE2_PROMPTS: dict[Stage2Scenario, str] = {
    "multi-hop": (
        "Look up `flight_budget_usd` and `usd_to_jpy`, multiply them with `eval_math`, "
        "and return a FinalAnswer."
    ),
    "self-correct": (
        "Find `tokyo_rain_aug_pct` in the KV store and return a valid FinalAnswer."
    ),
    "chaos": (
        "Look up `tokyo_rain_aug_pct` and respond strictly as a valid FinalAnswer JSON object."
    ),
}


class ToolCallBinding(BaseModel):
    """Links an assistant `tool_calls[i].id` on the wire to its `role=\"tool\"` response."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    track: str
    tool_call_id: str
    tool_name: str
    arguments: str
    response_preview: str | None = None
    matched: bool = False


class Stage2Report(BaseModel):
    """Combined Stage 2 execution report comparing Track A and Track B."""

    model_config = ConfigDict(frozen=True, extra="forbid", arbitrary_types_allowed=True)

    profile: str
    model: str
    provider: str
    base_url: str
    mode: Stage2Mode
    scenario: Stage2Scenario
    output_mode: OutputMode
    stream: bool
    offline: bool
    prompt: str
    max_steps: int
    max_output_retries: int
    track_a: ManualLoopResult | None = None
    track_b: PydanticIterResult | None = None
    tool_call_bindings: tuple[ToolCallBinding, ...] = ()
    trace_path: Path | None = None


class _MockSseByteStream(httpx.AsyncByteStream):
    """Emits chunked OpenAI-compatible SSE frames for offline Stage 2 streaming."""

    def __init__(self, frames: list[bytes]) -> None:
        self._frames = frames

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for frame in self._frames:
            yield frame


def _sse_frames_for_turn(
    model: str,
    *,
    content: str | None,
    tool_calls: list[dict[str, Any]] | None,
    finish_reason: str,
    prompt_tokens: int,
    completion_tokens: int,
) -> list[bytes]:
    frames: list[bytes] = []
    if tool_calls:
        for idx, tc in enumerate(tool_calls):
            fn = tc["function"]
            args = fn["arguments"]
            mid = max(1, len(args) // 2)
            first_chunk = {
                "id": "chatcmpl-s02",
                "object": "chat.completion.chunk",
                "created": 1700000100,
                "model": model,
                "choices": [
                    {
                        "index": 0,
                        "delta": {
                            "role": "assistant" if idx == 0 else None,
                            "tool_calls": [
                                {
                                    "index": idx,
                                    "id": tc["id"],
                                    "type": "function",
                                    "function": {"name": fn["name"], "arguments": args[:mid]},
                                }
                            ],
                        },
                    }
                ],
            }
            second_chunk = {
                "id": "chatcmpl-s02",
                "object": "chat.completion.chunk",
                "created": 1700000100,
                "model": model,
                "choices": [
                    {
                        "index": 0,
                        "delta": {
                            "tool_calls": [
                                {
                                    "index": idx,
                                    "function": {"arguments": args[mid:]},
                                }
                            ]
                        },
                    }
                ],
            }
            frames.append(f"data: {json.dumps(first_chunk)}\n\n".encode())
            frames.append(f"data: {json.dumps(second_chunk)}\n\n".encode())
    elif content is not None:
        mid = max(1, len(content) // 2)
        for piece in (content[:mid], content[mid:]):
            if not piece:
                continue
            chunk = {
                "id": "chatcmpl-s02",
                "object": "chat.completion.chunk",
                "created": 1700000100,
                "model": model,
                "choices": [{"index": 0, "delta": {"content": piece}}],
            }
            frames.append(f"data: {json.dumps(chunk)}\n\n".encode())

    final_chunk = {
        "id": "chatcmpl-s02",
        "object": "chat.completion.chunk",
        "created": 1700000100,
        "model": model,
        "choices": [{"index": 0, "delta": {}, "finish_reason": finish_reason}],
        "usage": {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": prompt_tokens + completion_tokens,
        },
    }
    frames.append(f"data: {json.dumps(final_chunk)}\n\n".encode())
    frames.append(b"data: [DONE]\n\n")
    return frames


def _build_turn_response(
    model: str,
    *,
    stream: bool,
    content: str | None = None,
    tool_calls: list[dict[str, Any]] | None = None,
    finish_reason: str = "stop",
    prompt_tokens: int = 40,
    completion_tokens: int = 18,
) -> httpx.Response:
    if stream:
        frames = _sse_frames_for_turn(
            model,
            content=content,
            tool_calls=tool_calls,
            finish_reason=finish_reason,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
        )
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            stream=_MockSseByteStream(frames),
        )

    message: dict[str, Any] = {"role": "assistant", "content": content}
    if tool_calls:
        message["tool_calls"] = tool_calls
    return httpx.Response(
        200,
        json={
            "id": "chatcmpl-s02",
            "object": "chat.completion",
            "created": 1700000100,
            "model": model,
            "choices": [{"index": 0, "finish_reason": finish_reason, "message": message}],
            "usage": {
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "total_tokens": prompt_tokens + completion_tokens,
            },
        },
    )


def build_stage2_offline_transport(
    model: str,
    *,
    scenario: Stage2Scenario = "multi-hop",
) -> httpx.MockTransport:
    """Create a deterministic offline `/chat/completions` transport for Stage 2 scenarios."""
    turn_counter = 0

    def _final_answer_response(
        *,
        stream: bool,
        uses_final_result: bool,
        call_id: str,
        payload_dict: dict[str, Any],
        prompt_tokens: int,
        completion_tokens: int,
    ) -> httpx.Response:
        encoded = json.dumps(payload_dict)
        if uses_final_result:
            return _build_turn_response(
                model,
                stream=stream,
                content=None,
                tool_calls=[
                    {
                        "id": call_id,
                        "type": "function",
                        "function": {"name": "final_result", "arguments": encoded},
                    }
                ],
                finish_reason="tool_calls",
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
            )
        return _build_turn_response(
            model,
            stream=stream,
            content=encoded,
            finish_reason="stop",
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
        )

    def _handler(request: httpx.Request) -> httpx.Response:
        nonlocal turn_counter
        turn_counter += 1
        body = json.loads(request.content.decode("utf-8"))
        stream = bool(body.get("stream", False))
        tools = body.get("tools", [])
        uses_final_result = any(
            isinstance(t, dict)
            and isinstance(t.get("function"), dict)
            and t["function"].get("name") == "final_result"
            for t in tools
        )

        if scenario == "chaos":
            return _build_turn_response(
                model,
                stream=stream,
                content="Sorry, I think Tokyo has some rain in August!",
                finish_reason="stop",
                prompt_tokens=35,
                completion_tokens=12,
            )

        if scenario == "self-correct":
            if turn_counter == 1:
                return _build_turn_response(
                    model,
                    stream=stream,
                    tool_calls=[
                        {
                            "id": "call_bad_key",
                            "type": "function",
                            "function": {
                                "name": "lookup_kv",
                                "arguments": '{"key": "missing_tokyo_key"}',
                            },
                        }
                    ],
                    finish_reason="tool_calls",
                    prompt_tokens=42,
                    completion_tokens=16,
                )
            if turn_counter == 2:
                return _build_turn_response(
                    model,
                    stream=stream,
                    tool_calls=[
                        {
                            "id": "call_rain",
                            "type": "function",
                            "function": {
                                "name": "lookup_kv",
                                "arguments": '{"key": "tokyo_rain_aug_pct"}',
                            },
                        }
                    ],
                    finish_reason="tool_calls",
                    prompt_tokens=72,
                    completion_tokens=16,
                )
            if turn_counter == 3:
                return _final_answer_response(
                    stream=stream,
                    uses_final_result=uses_final_result,
                    call_id="call_bad_final",
                    payload_dict={
                        "answer": "Initial uncalibrated guess.",
                        "confidence": 1.8,
                        "tools_used": ["lookup_kv"],
                    },
                    prompt_tokens=96,
                    completion_tokens=20,
                )
            return _final_answer_response(
                stream=stream,
                uses_final_result=uses_final_result,
                call_id="call_good_final",
                payload_dict={
                    "answer": "August rain probability in Tokyo is 37%.",
                    "confidence": 0.92,
                    "tools_used": ["lookup_kv"],
                },
                prompt_tokens=125,
                completion_tokens=22,
            )

        # Default: "multi-hop"
        if turn_counter == 1:
            return _build_turn_response(
                model,
                stream=stream,
                tool_calls=[
                    {
                        "id": "call_budget",
                        "type": "function",
                        "function": {
                            "name": "lookup_kv",
                            "arguments": '{"key": "flight_budget_usd"}',
                        },
                    },
                    {
                        "id": "call_rate",
                        "type": "function",
                        "function": {
                            "name": "lookup_kv",
                            "arguments": '{"key": "usd_to_jpy"}',
                        },
                    },
                ],
                finish_reason="tool_calls",
                prompt_tokens=45,
                completion_tokens=24,
            )
        if turn_counter == 2:
            return _build_turn_response(
                model,
                stream=stream,
                tool_calls=[
                    {
                        "id": "call_math",
                        "type": "function",
                        "function": {
                            "name": "eval_math",
                            "arguments": '{"expression": "1200 * 152.5"}',
                        },
                    }
                ],
                finish_reason="tool_calls",
                prompt_tokens=85,
                completion_tokens=18,
            )
        return _final_answer_response(
            stream=stream,
            uses_final_result=uses_final_result,
            call_id="call_final",
            payload_dict={
                "answer": "1200 USD equals 183000 JPY.",
                "confidence": 0.98,
                "tools_used": ["lookup_kv", "eval_math"],
            },
            prompt_tokens=115,
            completion_tokens=24,
        )

    return httpx.MockTransport(_handler)


def _extract_response_tool_calls(response_body: Any) -> list[tuple[str, str, str]]:
    if isinstance(response_body, dict):
        choices = response_body.get("choices")
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            return []
        message = choices[0].get("message")
        if not isinstance(message, dict):
            return []
        raw_tcs = message.get("tool_calls")
        if not isinstance(raw_tcs, list):
            return []
        extracted: list[tuple[str, str, str]] = []
        for idx, tc in enumerate(raw_tcs):
            if not isinstance(tc, dict) or not isinstance(tc.get("function"), dict):
                continue
            fn = tc["function"]
            tc_id = str(tc.get("id") or f"call_{idx}")
            extracted.append((tc_id, str(fn.get("name", "")), str(fn.get("arguments", ""))))
        return extracted

    if isinstance(response_body, str) and "data:" in response_body:
        assembler = ToolCallStreamAssembler()
        for chunk in parse_sse_lines(response_body.splitlines()):
            if chunk.raw_json is None:
                continue
            choices = chunk.raw_json.get("choices")
            if isinstance(choices, list) and choices and isinstance(choices[0], dict):
                delta = choices[0].get("delta")
                if isinstance(delta, dict) and isinstance(delta.get("tool_calls"), list):
                    assembler.feed_delta(delta["tool_calls"])
        return [(tc.id, tc.name, tc.arguments) for tc in assembler.finalize()]

    return []


def extract_tool_call_bindings(
    wire_events: Sequence[WireTraceEvent],
    *,
    track: str,
) -> tuple[ToolCallBinding, ...]:
    """Extract `assistant.tool_calls[].id` -> `role=\"tool\"` bindings from wire events."""
    seen_calls: list[tuple[str, str, str]] = []
    seen_ids: set[str] = set()
    tool_responses: dict[str, str] = {}

    for event in wire_events:
        req = event.request_body
        if isinstance(req, dict):
            msgs = req.get("messages")
            if isinstance(msgs, list):
                for msg in msgs:
                    if not isinstance(msg, dict):
                        continue
                    role = msg.get("role")
                    if role == "assistant" and isinstance(msg.get("tool_calls"), list):
                        for idx, tc in enumerate(msg["tool_calls"]):
                            if not isinstance(tc, dict) or not isinstance(tc.get("function"), dict):
                                continue
                            tc_id = str(tc.get("id") or f"call_{idx}")
                            if tc_id not in seen_ids:
                                seen_ids.add(tc_id)
                                fn = tc["function"]
                                seen_calls.append(
                                    (
                                        tc_id,
                                        str(fn.get("name", "")),
                                        str(fn.get("arguments", "")),
                                    )
                                )
                    elif role == "tool":
                        tc_id = msg.get("tool_call_id")
                        if isinstance(tc_id, str) and tc_id:
                            tool_responses[tc_id] = str(msg.get("content", ""))

        for tc_id, fn_name, fn_args in _extract_response_tool_calls(event.response_body):
            if tc_id not in seen_ids:
                seen_ids.add(tc_id)
                seen_calls.append((tc_id, fn_name, fn_args))

    bindings: list[ToolCallBinding] = []
    for tc_id, fn_name, fn_args in seen_calls:
        matched = tc_id in tool_responses
        preview = tool_responses[tc_id][:80] if matched else None
        bindings.append(
            ToolCallBinding(
                track=track,
                tool_call_id=tc_id,
                tool_name=fn_name,
                arguments=fn_args,
                response_preview=preview,
                matched=matched,
            )
        )
    return tuple(bindings)


def build_step_debugger_hook(
    *,
    console: Console,
    trace_path: Path | None = None,
    input_fn: Callable[[str], str] = input,
) -> Callable[[NodeTrace, Any], StepAction]:
    """Create an interactive `--step` debugger hook for Track B `Agent.iter()`."""

    def _step_hook(node: NodeTrace, run: Any) -> StepAction:
        tools_label = f" tools={list(node.tool_calls)}" if node.tool_calls else ""
        console.print(
            f"[bold cyan][STEP #{node.index}][/bold cyan] {node.node_type} "
            f"({escape(node.detail)}{escape(tools_label)})"
        )
        while True:
            try:
                cmd = input_fn("  [Enter=step | w=wire | m=messages | q=abort]: ").strip().lower()
            except (EOFError, KeyboardInterrupt):
                console.print("[yellow]Aborted step debugger.[/yellow]")
                return "abort"

            if cmd in ("", "n", "next", "c", "continue"):
                return "continue"
            if cmd in ("q", "quit", "abort"):
                return "abort"
            if cmd == "w":
                events = read_trace_events(trace_path) if trace_path is not None else []
                if not events:
                    console.print("[dim]  No completed wire events recorded yet.[/dim]")
                else:
                    latest = events[-1]
                    snippet = format_raw_json(
                        {
                            "seq": latest.seq,
                            "status_code": latest.status_code,
                            "request_body": latest.request_body,
                            "response_body": latest.response_body,
                        }
                    )
                    console.print(
                        Panel(
                            Syntax(snippet, "json", theme="ansi_dark", word_wrap=True),
                            title=f"Latest Wire Event (seq={latest.seq})",
                        )
                    )
                continue
            if cmd == "m":
                turns = summarize_messages(run.all_messages())
                if not turns:
                    console.print("[dim]  Message history is currently empty.[/dim]")
                else:
                    table = Table(title=f"Current Message History ({len(turns)} turns)")
                    table.add_column("#", justify="right")
                    table.add_column("Kind")
                    table.add_column("Parts")
                    for idx, turn in enumerate(turns, start=1):
                        parts_text = " | ".join(
                            f"{p.kind}:{p.content[:60]}" for p in turn.parts
                        )
                        table.add_row(str(idx), turn.kind, parts_text)
                    console.print(table)
                continue

            console.print("[yellow]  Unknown command. Use Enter, w, m, or q.[/yellow]")

    return _step_hook


async def run_stage2(
    config: LabConfig,
    *,
    profile_name: str | None = None,
    mode: Stage2Mode = "both",
    scenario: Stage2Scenario = "multi-hop",
    output_mode: OutputMode = "tool",
    stream: bool = False,
    offline: bool = False,
    step: bool = False,
    max_steps: int = 5,
    max_output_retries: int = 2,
    temperature: float | None = None,
    reasoning_effort: ReasoningEffort | None = None,
    prompt: str | None = None,
    traces_dir: Path | str | None = Path("traces"),
    console: Console | None = None,
    input_fn: Callable[[str], str] = input,
    track_a_transport: httpx.AsyncBaseTransport | None = None,
    track_b_transport: httpx.AsyncBaseTransport | None = None,
) -> Stage2Report:
    """Run Stage 2 Track A and/or Track B comparison across loops, outputs, and failures."""
    profile: ModelProfile = config.get_profile(profile_name)
    if profile.api_style != "openai_compat":
        raise ValueError(
            f"Profile '{profile.name}' uses api_style='{profile.api_style}'; "
            "Stage 2 requires an 'openai_compat' chat profile."
        )

    resolved_prompt = prompt if prompt is not None else DEFAULT_STAGE2_PROMPTS[scenario]
    run_id = f"s02-{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}"
    writer = (
        JsonlTraceWriter.for_run(run_id, traces_dir=traces_dir)
        if traces_dir is not None
        else None
    )
    trace_path = writer.path if writer is not None else None

    track_a_res: ManualLoopResult | None = None
    track_b_res: PydanticIterResult | None = None
    bindings: list[ToolCallBinding] = []

    if mode in ("both", "manual"):
        transport_a = track_a_transport
        if transport_a is None and offline:
            transport_a = build_stage2_offline_transport(profile.model, scenario=scenario)
        track_a_res = await run_manual_loop(
            profile,
            resolved_prompt,
            output_model=FinalAnswer,
            max_steps=max_steps,
            max_output_retries=max_output_retries,
            stream=stream,
            temperature=temperature,
            reasoning_effort=reasoning_effort,
            writer=writer,
            run_id=f"{run_id}-track-a",
            inner_transport=transport_a,
        )
        bindings.extend(extract_tool_call_bindings(track_a_res.wire_events, track="Track A"))

    if mode in ("both", "pydantic"):
        transport_b = track_b_transport
        if transport_b is None and offline:
            transport_b = build_stage2_offline_transport(profile.model, scenario=scenario)
        step_hook = (
            build_step_debugger_hook(
                console=console or Console(),
                trace_path=trace_path,
                input_fn=input_fn,
            )
            if step
            else None
        )
        track_b_res = await run_pydantic_iter(
            profile,
            resolved_prompt,
            output_model=FinalAnswer,
            output_mode=output_mode,
            max_steps=max_steps,
            max_output_retries=max_output_retries,
            stream=stream,
            temperature=temperature,
            reasoning_effort=reasoning_effort,
            writer=writer,
            run_id=f"{run_id}-track-b",
            inner_transport=transport_b,
            step_hook=step_hook,
        )
        bindings.extend(extract_tool_call_bindings(track_b_res.wire_events, track="Track B"))

    return Stage2Report(
        profile=profile.name,
        model=profile.model,
        provider=profile.provider,
        base_url=profile.base_url,
        mode=mode,
        scenario=scenario,
        output_mode=output_mode,
        stream=stream,
        offline=offline,
        prompt=resolved_prompt,
        max_steps=max_steps,
        max_output_retries=max_output_retries,
        track_a=track_a_res,
        track_b=track_b_res,
        tool_call_bindings=tuple(bindings),
        trace_path=trace_path,
    )


def _format_output_cell(output: BaseModel | None, error: str | None) -> str:
    if isinstance(output, FinalAnswer):
        return f"{output.answer} (conf={output.confidence:.2f}, tools={output.tools_used})"
    if output is not None:
        return repr(output)
    return error or "(none)"


def render_stage2_report(
    report: Stage2Report,
    console: Console,
    *,
    xray: bool = False,
) -> None:
    """Render Stage 2 Track A vs. Track B comparison and optional `--xray` wire diagnostics."""
    header = (
        f"Profile: [bold]{report.profile}[/bold] ({report.provider} / {report.model})\n"
        f"Mode: [bold]{report.mode}[/bold] | Scenario: [bold]{report.scenario}[/bold] | "
        f"Output Mode: [bold]{report.output_mode}[/bold]\n"
        f"Transport: {'offline mock' if report.offline else report.base_url} | "
        f"Stream: {report.stream} | max_steps={report.max_steps} | "
        f"max_output_retries={report.max_output_retries}\n"
        f"Trace file: {report.trace_path or '(memory only)'}"
    )
    console.print(Panel(header, title="Stage 2 — Manual ReAct Loop vs. Agent.iter()", expand=False))

    comp = Table(title="Track A vs. Track B Summary")
    comp.add_column("Track", style="bold")
    comp.add_column("Stop Reason")
    comp.add_column("Steps / Nodes", justify="right")
    comp.add_column("Retries / Hooks", justify="right")
    comp.add_column("Tokens (in/out)", justify="right")
    comp.add_column("Output / Error")

    if report.track_a is not None:
        ta = report.track_a
        tok = f"{ta.total_usage.prompt_tokens or 0}/{ta.total_usage.completion_tokens or 0}"
        comp.add_row(
            "Track A (manual)",
            ta.stop_reason,
            f"{len(ta.steps)} steps",
            f"{ta.output_retries_used} out-retries",
            tok,
            escape(_format_output_cell(ta.output, ta.last_validation_error)),
        )

    if report.track_b is not None:
        tb = report.track_b
        tok = f"{tb.usage.input_tokens}/{tb.usage.output_tokens}"
        comp.add_row(
            f"Track B (iter:{tb.output_mode})",
            tb.stop_reason,
            f"{len(tb.nodes)} nodes",
            f"{len(tb.capability_events)} hooks",
            tok,
            escape(_format_output_cell(tb.output, tb.error)),
        )

    console.print(comp)

    if report.track_a is not None:
        ta_table = Table(title="Track A — Manual Loop Steps")
        ta_table.add_column("Step", justify="right")
        ta_table.add_column("Finish")
        ta_table.add_column("Tools")
        ta_table.add_column("Validation Error")
        for step in report.track_a.steps:
            tools_str = ", ".join(f"{tc.name}({tc.id})" for tc in step.tool_calls) or "-"
            err_str = (step.validation_error or "-")[:80]
            ta_table.add_row(
                str(step.step),
                step.finish_reason or "-",
                escape(tools_str),
                escape(err_str),
            )
        console.print(ta_table)

    if report.track_b is not None:
        tb_table = Table(title="Track B — Agent.iter() Nodes")
        tb_table.add_column("#", justify="right")
        tb_table.add_column("Node")
        tb_table.add_column("Tool Calls")
        tb_table.add_column("Detail")
        for node in report.track_b.nodes:
            tb_table.add_row(
                str(node.index),
                node.node_type,
                escape(", ".join(node.tool_calls) or "-"),
                escape(node.detail),
            )
        console.print(tb_table)

        hook_table = Table(title="Track B — HarnessObserverCapability Hooks")
        hook_table.add_column("Step", justify="right")
        hook_table.add_column("Hook")
        hook_table.add_column("Detail")
        for ev in report.track_b.capability_events:
            hook_table.add_row(str(ev.run_step), ev.hook, escape(ev.detail))
        console.print(hook_table)

    if not xray:
        return

    bind_table = Table(title="X-Ray — Wire `tool_call_id` <-> `role=\"tool\"` Bindings")
    bind_table.add_column("Track")
    bind_table.add_column("tool_call_id")
    bind_table.add_column("Tool")
    bind_table.add_column("Arguments")
    bind_table.add_column("Matched")
    bind_table.add_column("role=\"tool\" Content")
    for b in report.tool_call_bindings:
        bind_table.add_row(
            b.track,
            b.tool_call_id,
            b.tool_name,
            escape(b.arguments),
            "[green]yes[/green]" if b.matched else "[yellow]no (final/unanswered)[/yellow]",
            escape(b.response_preview or "-"),
        )
    console.print(bind_table)

    wire_notes: list[str] = []
    if report.track_a is not None and report.track_a.wire_events:
        req_a = report.track_a.wire_events[0].request_body
        if isinstance(req_a, dict):
            a_tools = [t["function"]["name"] for t in req_a.get("tools", []) if isinstance(t, dict)]
            wire_notes.append(f"Track A wire tools[]: {a_tools} (JSON schema in system prompt)")
    if report.track_b is not None and report.track_b.wire_events:
        req_b = report.track_b.wire_events[0].request_body
        if isinstance(req_b, dict):
            b_tools = [t["function"]["name"] for t in req_b.get("tools", []) if isinstance(t, dict)]
            resp_fmt = req_b.get("response_format")
            wire_notes.append(
                f"Track B ({report.output_mode}) wire tools[]: {b_tools} | "
                f"response_format={resp_fmt}"
            )
    if report.trace_path is not None and report.trace_path.is_file():
        trace_count = len(read_trace_events(report.trace_path))
        wire_notes.append(f"Redacted JSONL events written: {trace_count} -> {report.trace_path}")

    if wire_notes:
        console.print(Panel("\n".join(wire_notes), title="X-Ray — Wire Mechanics", expand=False))
