"""Offline deterministic unit tests for Stage 2 Part 2.2 (Track B `Agent.iter()`)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic_ai import ModelMessage, ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from harness_lab.config import ModelProfile
from harness_lab.core.tracer import read_trace_events
from harness_lab.stages.s02_manual_vs_iter.track_a_loop import FinalAnswer
from harness_lab.stages.s02_manual_vs_iter.track_b_iter import (
    HarnessObserverCapability,
    build_stage2_agent,
    run_pydantic_iter,
    sanitize_history_for_resume,
)


def _local_profile(*, name: str = "workhorse", temperature: float = 0.1) -> ModelProfile:
    return ModelProfile(
        name=name,
        role=name,
        provider="ollama",
        base_url="http://localhost:11434/v1",
        native_base_url="http://localhost:11434",
        model="qwen3.8:27b",
        api_style="openai_compat",
        num_ctx=32768,
        keep_alive="30m",
        temperature=temperature,
        est_ram_gb=22.0,
        is_cloud=False,
        enabled=True,
    )


class _ChunkedByteStream(httpx.AsyncByteStream):
    """Emits arbitrary SSE byte chunks to test `node.stream(run.ctx)`."""

    def __init__(self, chunks: list[bytes]) -> None:
        self._chunks = chunks

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for chunk in self._chunks:
            yield chunk


def test_track_b_iter_multi_hop_parallel_tools_nodes_and_capability_hooks(tmp_path: Path) -> None:
    recorded_payloads: list[dict[str, Any]] = []
    fixed_now = datetime(2026, 11, 29, 8, 0, 0, tzinfo=UTC)

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        recorded_payloads.append(body)
        turn = len(recorded_payloads)

        if turn == 1:
            return httpx.Response(
                200,
                json={
                    "id": "chatcmpl-1",
                    "object": "chat.completion",
                    "created": 1700000001,
                    "model": "qwen3.8:27b",
                    "choices": [
                        {
                            "index": 0,
                            "finish_reason": "tool_calls",
                            "message": {
                                "role": "assistant",
                                "content": None,
                                "tool_calls": [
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
                            },
                        }
                    ],
                    "usage": {"prompt_tokens": 50, "completion_tokens": 20, "total_tokens": 70},
                },
            )
        if turn == 2:
            return httpx.Response(
                200,
                json={
                    "id": "chatcmpl-2",
                    "object": "chat.completion",
                    "created": 1700000002,
                    "model": "qwen3.8:27b",
                    "choices": [
                        {
                            "index": 0,
                            "finish_reason": "tool_calls",
                            "message": {
                                "role": "assistant",
                                "content": None,
                                "tool_calls": [
                                    {
                                        "id": "call_math",
                                        "type": "function",
                                        "function": {
                                            "name": "eval_math",
                                            "arguments": '{"expression": "1200 * 152.5"}',
                                        },
                                    }
                                ],
                            },
                        }
                    ],
                    "usage": {"prompt_tokens": 80, "completion_tokens": 15, "total_tokens": 95},
                },
            )
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl-3",
                "object": "chat.completion",
                "created": 1700000003,
                "model": "qwen3.8:27b",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "tool_calls",
                        "message": {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [
                                {
                                    "id": "call_final",
                                    "type": "function",
                                    "function": {
                                        "name": "final_result",
                                        "arguments": json.dumps(
                                            {
                                                "answer": "1200 USD is 183000 JPY.",
                                                "confidence": 0.99,
                                                "tools_used": ["lookup_kv", "eval_math"],
                                            }
                                        ),
                                    },
                                }
                            ],
                        },
                    }
                ],
                "usage": {"prompt_tokens": 110, "completion_tokens": 25, "total_tokens": 135},
            },
        )

    trace_path = tmp_path / "track_b_multi.jsonl"
    result = asyncio.run(
        run_pydantic_iter(
            _local_profile(),
            "Convert flight_budget_usd using usd_to_jpy.",
            now_utc=fixed_now,
            trace_path=trace_path,
            run_id="s02-part22-multi",
            inner_transport=httpx.MockTransport(handler),
        )
    )

    assert result.stop_reason == "completed"
    assert isinstance(result.output, FinalAnswer)
    assert result.output.answer == "1200 USD is 183000 JPY."
    assert result.output.tools_used == ["lookup_kv", "eval_math"]

    assert [n.node_type for n in result.nodes] == [
        "UserPromptNode",
        "ModelRequestNode",
        "CallToolsNode",
        "ModelRequestNode",
        "CallToolsNode",
        "ModelRequestNode",
        "CallToolsNode",
        "End",
    ]
    assert result.nodes[2].tool_calls == ("lookup_kv", "lookup_kv")
    assert result.nodes[4].tool_calls == ("eval_math",)
    assert result.nodes[6].tool_calls == ("final_result",)

    # Verify ToolOutput injects synthetic `final_result` alongside regular tools on the wire
    tool_names_sent = [t["function"]["name"] for t in recorded_payloads[0]["tools"]]
    assert set(tool_names_sent) == {
        "get_current_time",
        "eval_math",
        "lookup_kv",
        "final_result",
    }

    # Verify exact tool_call_id -> role="tool" binding on Turn 2
    turn2_tool_msgs = [m for m in recorded_payloads[1]["messages"] if m["role"] == "tool"]
    assert turn2_tool_msgs == [
        {"role": "tool", "tool_call_id": "call_budget", "content": "1200"},
        {"role": "tool", "tool_call_id": "call_rate", "content": "152.5"},
    ]

    hooks_seen = [ev.hook for ev in result.capability_events]
    assert "before_model_request" in hooks_seen
    assert "after_model_request" in hooks_seen
    assert hooks_seen.count("before_tool_execute") == 3
    assert hooks_seen.count("after_tool_execute") == 3
    assert hooks_seen[-1] == "after_output_validate"

    assert result.usage.requests == 3
    assert result.usage.input_tokens == 240
    assert result.usage.output_tokens == 60

    events = read_trace_events(trace_path)
    assert len(events) == 3
    assert [e.seq for e in events] == [1, 2, 3]


@pytest.mark.parametrize("mode", ["tool", "native", "prompted"])
def test_track_b_output_modes_wire_differences(mode: str) -> None:
    captured_bodies: list[dict[str, Any]] = []
    answer_json = json.dumps(
        {"answer": f"mode={mode}", "confidence": 0.9, "tools_used": []}
    )

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        captured_bodies.append(body)
        if mode == "tool":
            message: dict[str, Any] = {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": "call_out",
                        "type": "function",
                        "function": {"name": "final_result", "arguments": answer_json},
                    }
                ],
            }
            finish_reason = "tool_calls"
        else:
            message = {"role": "assistant", "content": answer_json}
            finish_reason = "stop"

        return httpx.Response(
            200,
            json={
                "id": "chatcmpl-mode",
                "object": "chat.completion",
                "created": 1700000010,
                "model": "qwen3.8:27b",
                "choices": [{"index": 0, "finish_reason": finish_reason, "message": message}],
                "usage": {"prompt_tokens": 20, "completion_tokens": 10, "total_tokens": 30},
            },
        )

    res = asyncio.run(
        run_pydantic_iter(
            _local_profile(),
            "Return FinalAnswer.",
            output_mode=mode,  # type: ignore[arg-type]
            inner_transport=httpx.MockTransport(handler),
        )
    )
    assert res.stop_reason == "completed"
    assert isinstance(res.output, FinalAnswer)
    assert res.output.answer == f"mode={mode}"

    wire_req = captured_bodies[0]
    tool_names = [t["function"]["name"] for t in wire_req.get("tools", [])]
    if mode == "tool":
        assert "final_result" in tool_names
        assert "response_format" not in wire_req
    elif mode == "native":
        assert "final_result" not in tool_names
        assert wire_req["response_format"]["type"] == "json_schema"
    else:
        assert "final_result" not in tool_names
        assert wire_req["response_format"] == {"type": "json_object"}
        system_msgs = " ".join(
            m["content"] for m in wire_req["messages"] if m["role"] == "system"
        )
        assert "FinalAnswer" in system_msgs


def test_track_b_output_validation_retry_and_exhaustion() -> None:
    payloads: list[dict[str, Any]] = []

    def self_correct_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        payloads.append(body)
        if len(payloads) == 1:
            return httpx.Response(
                200,
                json={
                    "id": "c1",
                    "object": "chat.completion",
                    "created": 1700000020,
                    "model": "qwen3.8:27b",
                    "choices": [
                        {
                            "index": 0,
                            "finish_reason": "tool_calls",
                            "message": {
                                "role": "assistant",
                                "content": None,
                                "tool_calls": [
                                    {
                                        "id": "call_bad_out",
                                        "type": "function",
                                        "function": {
                                            "name": "final_result",
                                            "arguments": json.dumps(
                                                {
                                                    "answer": "bad",
                                                    "confidence": 1.8,
                                                    "tools_used": [],
                                                }
                                            ),
                                        },
                                    }
                                ],
                            },
                        }
                    ],
                },
            )
        return httpx.Response(
            200,
            json={
                "id": "c2",
                "object": "chat.completion",
                "created": 1700000021,
                "model": "qwen3.8:27b",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "tool_calls",
                        "message": {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [
                                {
                                    "id": "call_good_out",
                                    "type": "function",
                                    "function": {
                                        "name": "final_result",
                                        "arguments": json.dumps(
                                            {
                                                "answer": "fixed",
                                                "confidence": 0.85,
                                                "tools_used": [],
                                            }
                                        ),
                                    },
                                }
                            ],
                        },
                    }
                ],
            },
        )

    corrected = asyncio.run(
        run_pydantic_iter(
            _local_profile(),
            "Return FinalAnswer.",
            max_output_retries=2,
            inner_transport=httpx.MockTransport(self_correct_handler),
        )
    )
    assert corrected.stop_reason == "completed"
    assert isinstance(corrected.output, FinalAnswer)
    assert corrected.output.confidence == pytest.approx(0.85)
    assert any(ev.hook == "on_output_validate_error" for ev in corrected.capability_events)
    assert any(ev.hook == "after_output_validate" for ev in corrected.capability_events)

    # Verify RetryPromptPart was sent back bound to tool_call_id="call_bad_out"
    retry_tool_msg = payloads[1]["messages"][-1]
    assert retry_tool_msg["role"] == "tool"
    assert retry_tool_msg["tool_call_id"] == "call_bad_out"
    assert "confidence" in retry_tool_msg["content"]

    def always_bad_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "id": "c-bad",
                "object": "chat.completion",
                "created": 1700000022,
                "model": "qwen3.8:27b",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": "plain prose instead of tool"},
                    }
                ],
            },
        )

    exhausted = asyncio.run(
        run_pydantic_iter(
            _local_profile(),
            "Return FinalAnswer.",
            max_output_retries=1,
            max_steps=10,
            inner_transport=httpx.MockTransport(always_bad_handler),
        )
    )
    assert exhausted.stop_reason == "output_retries_exhausted"
    assert exhausted.output is None
    assert exhausted.error is not None
    assert exhausted.usage.requests == 2


def test_track_b_model_retry_tool_recovery_and_usage_limit_exceeded() -> None:
    calls = 0

    def tool_retry_handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        body = json.loads(request.content.decode("utf-8"))
        if calls == 1:
            return httpx.Response(
                200,
                json={
                    "id": "tr-1",
                    "object": "chat.completion",
                    "created": 1700000030,
                    "model": "qwen3.8:27b",
                    "choices": [
                        {
                            "index": 0,
                            "finish_reason": "tool_calls",
                            "message": {
                                "role": "assistant",
                                "content": None,
                                "tool_calls": [
                                    {
                                        "id": "call_missing",
                                        "type": "function",
                                        "function": {
                                            "name": "lookup_kv",
                                            "arguments": '{"key": "not_here"}',
                                        },
                                    }
                                ],
                            },
                        }
                    ],
                },
            )
        if calls == 2:
            assert "Available keys:" in body["messages"][-1]["content"]
            return httpx.Response(
                200,
                json={
                    "id": "tr-2",
                    "object": "chat.completion",
                    "created": 1700000031,
                    "model": "qwen3.8:27b",
                    "choices": [
                        {
                            "index": 0,
                            "finish_reason": "tool_calls",
                            "message": {
                                "role": "assistant",
                                "content": None,
                                "tool_calls": [
                                    {
                                        "id": "call_ok",
                                        "type": "function",
                                        "function": {
                                            "name": "lookup_kv",
                                            "arguments": '{"key": "workhorse_model"}',
                                        },
                                    }
                                ],
                            },
                        }
                    ],
                },
            )
        return httpx.Response(
            200,
            json={
                "id": "tr-3",
                "object": "chat.completion",
                "created": 1700000032,
                "model": "qwen3.8:27b",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "tool_calls",
                        "message": {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [
                                {
                                    "id": "call_done",
                                    "type": "function",
                                    "function": {
                                        "name": "final_result",
                                        "arguments": json.dumps(
                                            {
                                                "answer": "qwen3.8:27b",
                                                "confidence": 1.0,
                                                "tools_used": ["lookup_kv"],
                                            }
                                        ),
                                    },
                                }
                            ],
                        },
                    }
                ],
            },
        )

    recovered = asyncio.run(
        run_pydantic_iter(
            _local_profile(),
            "Find workhorse_model.",
            inner_transport=httpx.MockTransport(tool_retry_handler),
        )
    )
    assert recovered.stop_reason == "completed"
    assert isinstance(recovered.output, FinalAnswer)
    assert recovered.output.answer == "qwen3.8:27b"

    def infinite_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "id": "inf",
                "object": "chat.completion",
                "created": 1700000033,
                "model": "qwen3.8:27b",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "tool_calls",
                        "message": {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [
                                {
                                    "id": "call_inf",
                                    "type": "function",
                                    "function": {
                                        "name": "lookup_kv",
                                        "arguments": '{"key": "lab_memory_gb"}',
                                    },
                                }
                            ],
                        },
                    }
                ],
            },
        )

    capped = asyncio.run(
        run_pydantic_iter(
            _local_profile(),
            "Loop forever.",
            max_steps=2,
            inner_transport=httpx.MockTransport(infinite_handler),
        )
    )
    assert capped.stop_reason == "usage_limit_exceeded"
    assert capped.output is None
    assert capped.error is not None
    assert capped.usage.requests == 2


def test_track_b_streaming_node_events() -> None:
    turn = 0

    def sse_handler(request: httpx.Request) -> httpx.Response:
        nonlocal turn
        turn += 1
        if turn == 1:
            chunks = [
                (
                    b'data: {"id":"s1","object":"chat.completion.chunk","created":1700000040,'
                    b'"model":"qwen3.8:27b","choices":[{"index":0,"delta":{"role":"assistant",'
                    b'"tool_calls":[{"index":0,"id":"c1","type":"function",'
                    b'"function":{"name":"lookup_kv","arguments":"{\\"key\\""}}]}}]}\n\n'
                ),
                (
                    b'data: {"id":"s1","object":"chat.completion.chunk","created":1700000040,'
                    b'"model":"qwen3.8:27b","choices":[{"index":0,"delta":{'
                    b'"tool_calls":[{"index":0,"function":'
                    b'{"arguments":": \\"tokyo_rain_aug_pct\\"}"}}'
                    b']},"finish_reason":"tool_calls"}],'
                    b'"usage":{"prompt_tokens":30,"completion_tokens":10,"total_tokens":40}}\n\n'
                    b"data: [DONE]\n\n"
                ),
            ]
            return httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                stream=_ChunkedByteStream(chunks),
            )

        final_chunks = [
            (
                b'data: {"id":"s2","object":"chat.completion.chunk","created":1700000041,'
                b'"model":"qwen3.8:27b","choices":[{"index":0,"delta":{"role":"assistant",'
                b'"tool_calls":[{"index":0,"id":"c2","type":"function",'
                b'"function":{"name":"final_result",'
                b'"arguments":"{\\"answer\\": \\"37%\\","}}]}}]}\n\n'
            ),
            (
                b'data: {"id":"s2","object":"chat.completion.chunk","created":1700000041,'
                b'"model":"qwen3.8:27b","choices":[{"index":0,"delta":{"tool_calls":[{"index":0,'
                b'"function":{"arguments":" \\"confidence\\": 0.96, '
                b'\\"tools_used\\": [\\"lookup_kv\\"]}"}}]},"finish_reason":"tool_calls"}],'
                b'"usage":{"prompt_tokens":50,"completion_tokens":15,"total_tokens":65}}\n\n'
                b"data: [DONE]\n\n"
            ),
        ]
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            stream=_ChunkedByteStream(final_chunks),
        )

    observed_stream_events: list[str] = []
    res = asyncio.run(
        run_pydantic_iter(
            _local_profile(),
            "What is tokyo_rain_aug_pct?",
            stream=True,
            on_stream_event=lambda ev: observed_stream_events.append(type(ev).__name__),
            inner_transport=httpx.MockTransport(sse_handler),
        )
    )
    assert res.stop_reason == "completed"
    assert isinstance(res.output, FinalAnswer)
    assert res.output.answer == "37%"
    assert "FunctionToolCallEvent" in observed_stream_events
    assert "FunctionToolResultEvent" in observed_stream_events
    assert any(n.stream_event_kinds for n in res.nodes)


def test_track_b_step_abort_sanitizes_orphaned_tool_calls_and_for_run_isolation() -> None:
    def step_fn(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        return ModelResponse(
            parts=[
                ToolCallPart(
                    tool_name="lookup_kv",
                    args={"key": "lab_memory_gb"},
                    tool_call_id="orphan_1",
                )
            ]
        )

    aborted = asyncio.run(
        run_pydantic_iter(
            _local_profile(),
            "Abort before executing tools.",
            model_override=FunctionModel(step_fn),
            step_hook=lambda node, _run: (
                "abort" if node.node_type == "CallToolsNode" else "continue"
            ),
        )
    )
    assert aborted.stop_reason == "aborted"
    assert aborted.output is None
    assert aborted.nodes[-1].node_type == "CallToolsNode"
    assert "[aborted]" in aborted.nodes[-1].detail
    # Raw history has the trailing ToolCallPart response, while safe_history strips it cleanly.
    assert isinstance(aborted.all_messages[-1], ModelResponse)
    assert len(aborted.safe_history) == len(aborted.all_messages) - 1
    assert sanitize_history_for_resume([ModelResponse(parts=[TextPart("ok")])])

    # Verify HarnessObserverCapability.for_run isolates per-run state across runs on one Agent.
    base_observer = HarnessObserverCapability()
    agent = build_stage2_agent(
        FunctionModel(
            lambda _msgs, _info: ModelResponse(
                parts=[
                    ToolCallPart(
                        tool_name="final_result",
                        args={"answer": "ok", "confidence": 1.0, "tools_used": []},
                        tool_call_id="c_iso",
                    )
                ]
            )
        ),
        capabilities=[base_observer],
    )
    asyncio.run(agent.run("First run"))
    asyncio.run(agent.run("Second run"))
    assert base_observer.events == []
