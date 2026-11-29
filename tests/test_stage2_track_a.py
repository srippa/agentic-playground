"""Offline deterministic unit tests for Stage 2 Part 2.1 (Track A manual ReAct loop)."""

from __future__ import annotations

import ast
import asyncio
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest

from harness_lab.config import ModelProfile
from harness_lab.core.tracer import read_trace_events
from harness_lab.stages.s02_manual_vs_iter.tools import (
    build_tool_registry,
    dispatch_tool_call,
    eval_math,
    get_current_time,
    lookup_kv,
)
from harness_lab.stages.s02_manual_vs_iter.track_a_loop import (
    FinalAnswer,
    ToolCallStreamAssembler,
    run_manual_loop,
)

REPO_ROOT = Path(__file__).resolve().parent.parent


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
    """Emits arbitrary byte boundaries so split SSE tool-call fragments are tested."""

    def __init__(self, chunks: list[bytes]) -> None:
        self._chunks = chunks

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for chunk in self._chunks:
            yield chunk


def test_eval_math_valid_arithmetic_and_rejects_unsafe_ast() -> None:
    assert eval_math("2 + 3 * 4") == "14"
    assert eval_math("(1200 * 152.5) / 2") == "91500"
    assert eval_math("-5 + 2**3") == "3"
    assert eval_math("7 // 2") == "3"
    assert eval_math("7 % 4") == "3"

    unsafe_expressions = [
        "__import__('os').system('ls')",
        "open('/etc/passwd').read()",
        "(1).__class__",
        "x + 1",
        "True + 1",
        "2 ** 1000",
        "1 / 0",
        "1 % 0",
        "0 ** -1",
        "",
        "1 + " * 100 + "1",
    ]
    for bad in unsafe_expressions:
        with pytest.raises(ValueError):
            eval_math(bad)


def test_get_current_time_and_lookup_kv_and_dispatch() -> None:
    fixed = datetime(2026, 11, 29, 8, 0, 0, tzinfo=UTC)
    assert get_current_time("UTC", now_utc=fixed) == "2026-11-29T08:00:00+00:00"
    assert get_current_time("Asia/Tokyo", now_utc=fixed) == "2026-11-29T17:00:00+09:00"

    with pytest.raises(ValueError, match="Unknown IANA timezone"):
        get_current_time("Mars/Olympus_Mons", now_utc=fixed)

    assert lookup_kv("tokyo_rain_aug_pct") == "37"
    with pytest.raises(KeyError, match="Available keys"):
        lookup_kv("does_not_exist")

    registry = build_tool_registry(now_utc=fixed)
    out, ok = dispatch_tool_call("unknown_tool", "{}", registry=registry)
    assert not ok
    assert "unknown tool" in out.lower()

    out, ok = dispatch_tool_call("eval_math", "{not json", registry=registry)
    assert not ok
    assert "invalid json" in out.lower()

    out, ok = dispatch_tool_call("eval_math", '["not-a-dict"]', registry=registry)
    assert not ok
    assert "json object" in out.lower()


def test_track_a_loop_multi_hop_and_parallel_tool_calls_with_wire_trace(tmp_path: Path) -> None:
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
                    "choices": [
                        {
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
                    "usage": {"prompt_tokens": 40, "completion_tokens": 18, "total_tokens": 58},
                },
            )
        if turn == 2:
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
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
                    "usage": {"prompt_tokens": 75, "completion_tokens": 14, "total_tokens": 89},
                },
            )
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {
                            "role": "assistant",
                            "content": json.dumps(
                                {
                                    "answer": "1200 USD equals 183000 JPY.",
                                    "confidence": 0.98,
                                    "tools_used": ["lookup_kv", "eval_math"],
                                }
                            ),
                        },
                    }
                ],
                "usage": {"prompt_tokens": 100, "completion_tokens": 22, "total_tokens": 122},
            },
        )

    trace_path = tmp_path / "track_a_multi.jsonl"
    result = asyncio.run(
        run_manual_loop(
            _local_profile(),
            "Convert flight_budget_usd using usd_to_jpy.",
            tool_registry=build_tool_registry(now_utc=fixed_now),
            trace_path=trace_path,
            run_id="s02-part21-multi",
            inner_transport=httpx.MockTransport(handler),
        )
    )

    assert result.stop_reason == "completed"
    assert isinstance(result.output, FinalAnswer)
    assert result.output.answer == "1200 USD equals 183000 JPY."
    assert result.output.tools_used == ["lookup_kv", "eval_math"]
    assert len(result.steps) == 3
    assert result.output_retries_used == 0

    # Verify exact tool_call_id bindings sent on Turn 2 & Turn 3 wire payloads
    turn2_tool_msgs = [m for m in recorded_payloads[1]["messages"] if m["role"] == "tool"]
    assert turn2_tool_msgs == [
        {"role": "tool", "tool_call_id": "call_budget", "content": "1200"},
        {"role": "tool", "tool_call_id": "call_rate", "content": "152.5"},
    ]
    turn3_tool_msgs = [m for m in recorded_payloads[2]["messages"] if m["role"] == "tool"]
    assert turn3_tool_msgs[-1] == {
        "role": "tool",
        "tool_call_id": "call_math",
        "content": "183000",
    }

    assert result.total_usage.prompt_tokens == 215
    assert result.total_usage.completion_tokens == 54
    assert result.total_usage.total_tokens == 269

    events = read_trace_events(trace_path)
    assert len(events) == 3
    assert [e.seq for e in events] == [1, 2, 3]


def test_track_a_schema_validation_self_correction_and_retry_exhaustion() -> None:
    recorded_payloads: list[dict[str, Any]] = []

    def self_correct_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        recorded_payloads.append(body)
        if len(recorded_payloads) == 1:
            # confidence > 1.0 violates FinalAnswer schema
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "finish_reason": "stop",
                            "message": {
                                "role": "assistant",
                                "content": json.dumps(
                                    {
                                        "answer": "Initial guess",
                                        "confidence": 1.7,
                                        "tools_used": [],
                                    }
                                ),
                            },
                        }
                    ],
                },
            )
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {
                            "role": "assistant",
                            "content": json.dumps(
                                {
                                    "answer": "Corrected answer",
                                    "confidence": 0.9,
                                    "tools_used": [],
                                }
                            ),
                        },
                    }
                ],
            },
        )

    res = asyncio.run(
        run_manual_loop(
            _local_profile(),
            "Return FinalAnswer.",
            max_output_retries=2,
            inner_transport=httpx.MockTransport(self_correct_handler),
        )
    )
    assert res.stop_reason == "completed"
    assert res.output_retries_used == 1
    assert isinstance(res.output, FinalAnswer)
    assert res.output.confidence == pytest.approx(0.9)
    assert res.steps[0].validation_error is not None
    assert "confidence" in res.steps[0].validation_error

    # Verify exact Pydantic ValidationError was fed back in Turn 2 user message
    retry_msg = recorded_payloads[1]["messages"][-1]
    assert retry_msg["role"] == "user"
    assert "confidence" in retry_msg["content"]
    assert "less than or equal to 1" in retry_msg["content"]

    # Now verify retry exhaustion stops after 1 initial + 2 retries = 3 calls
    always_invalid_calls = 0

    def always_bad_handler(request: httpx.Request) -> httpx.Response:
        nonlocal always_invalid_calls
        always_invalid_calls += 1
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": "not valid json at all"},
                    }
                ],
            },
        )

    exhausted = asyncio.run(
        run_manual_loop(
            _local_profile(),
            "Return FinalAnswer.",
            max_output_retries=2,
            max_steps=10,
            inner_transport=httpx.MockTransport(always_bad_handler),
        )
    )
    assert always_invalid_calls == 3
    assert exhausted.stop_reason == "output_retries_exhausted"
    assert exhausted.output is None
    assert exhausted.output_retries_used == 2
    assert exhausted.last_validation_error is not None


def test_track_a_max_steps_breaker_and_tool_error_recovery() -> None:
    def infinite_tools_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "finish_reason": "tool_calls",
                        "message": {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [
                                {
                                    "id": "call_loop",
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
        run_manual_loop(
            _local_profile(),
            "Loop forever.",
            max_steps=3,
            inner_transport=httpx.MockTransport(infinite_tools_handler),
        )
    )
    assert capped.stop_reason == "max_steps_exceeded"
    assert capped.output is None
    assert len(capped.steps) == 3

    # Tool error recovery: Turn 1 calls bad key -> Turn 2 recovers with valid key -> Turn 3 JSON
    turn_idx = 0

    def recovery_handler(request: httpx.Request) -> httpx.Response:
        nonlocal turn_idx
        turn_idx += 1
        body = json.loads(request.content.decode("utf-8"))
        if turn_idx == 1:
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "finish_reason": "tool_calls",
                            "message": {
                                "role": "assistant",
                                "content": None,
                                "tool_calls": [
                                    {
                                        "id": "call_bad",
                                        "type": "function",
                                        "function": {
                                            "name": "lookup_kv",
                                            "arguments": '{"key": "missing_key"}',
                                        },
                                    }
                                ],
                            },
                        }
                    ]
                },
            )
        if turn_idx == 2:
            assert "Available keys:" in body["messages"][-1]["content"]
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "finish_reason": "tool_calls",
                            "message": {
                                "role": "assistant",
                                "content": None,
                                "tool_calls": [
                                    {
                                        "id": "call_good",
                                        "type": "function",
                                        "function": {
                                            "name": "lookup_kv",
                                            "arguments": '{"key": "workhorse_model"}',
                                        },
                                    }
                                ],
                            },
                        }
                    ]
                },
            )
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {
                            "role": "assistant",
                            "content": json.dumps(
                                {
                                    "answer": "Workhorse is qwen3.8:27b.",
                                    "confidence": 1.0,
                                    "tools_used": ["lookup_kv"],
                                }
                            ),
                        },
                    }
                ]
            },
        )

    recovered = asyncio.run(
        run_manual_loop(
            _local_profile(),
            "Find workhorse model.",
            inner_transport=httpx.MockTransport(recovery_handler),
        )
    )
    assert recovered.stop_reason == "completed"
    assert recovered.steps[0].tool_results[0].ok is False
    assert recovered.steps[1].tool_results[0].ok is True
    assert recovered.steps[1].tool_results[0].output == "qwen3.8:27b"


def test_stream_tool_call_fragment_reassembly_and_fenced_output() -> None:
    assembler = ToolCallStreamAssembler()
    assembler.feed_delta(
        [
            {"index": 1, "id": "call_b", "function": {"name": "eval_math", "arguments": '{"ex'}},
            {"index": 0, "id": "call_a", "function": {"name": "lookup_kv", "arguments": '{"k'}},
        ]
    )
    assembler.feed_delta(
        [
            {"index": 0, "function": {"arguments": 'ey": "lab_memory_gb"}'}},
            {"index": 1, "function": {"arguments": 'pression": "64 - 46"}'}},
        ]
    )
    calls = assembler.finalize()
    assert [(c.id, c.name, c.arguments) for c in calls] == [
        ("call_a", "lookup_kv", '{"key": "lab_memory_gb"}'),
        ("call_b", "eval_math", '{"expression": "64 - 46"}'),
    ]

    stream_turn = 0

    def sse_handler(request: httpx.Request) -> httpx.Response:
        nonlocal stream_turn
        stream_turn += 1
        if stream_turn == 1:
            chunks = [
                (
                    b'data: {"choices":[{"delta":{"tool_calls":'
                    b'[{"index":0,"id":"c1","function":{"name":"lookup_kv","arguments":"{\\"key\\""}}'
                    b"]}}]}\n\n"
                ),
                (
                    b'data: {"choices":[{"delta":{"tool_calls":'
                    b'[{"index":0,"function":{"arguments":": \\"tokyo_rain_aug_pct\\"}"}}'
                    b']},"finish_reason":"tool_calls"}],'
                    b'"usage":{"prompt_tokens":25,"completion_tokens":10,"total_tokens":35}}\n\n'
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
                b'data: {"choices":[{"delta":{"content":'
                b'"<think>Checking rain %</think>\\n```json\\n"}}]}\n\n'
            ),
            (
                b'data: {"choices":[{"delta":{"content":'
                b'"{\\"answer\\": \\"37%\\", \\"confidence\\": 0.95, '
                b'\\"tools_used\\": [\\"lookup_kv\\"]}'
                b'\\n```"},"finish_reason":"stop"}],'
                b'"usage":{"prompt_tokens":45,"completion_tokens":20,"total_tokens":65}}\n\n'
                b"data: [DONE]\n\n"
            ),
        ]
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            stream=_ChunkedByteStream(final_chunks),
        )

    res = asyncio.run(
        run_manual_loop(
            _local_profile(),
            "What is tokyo_rain_aug_pct?",
            stream=True,
            inner_transport=httpx.MockTransport(sse_handler),
        )
    )
    assert res.stop_reason == "completed"
    assert isinstance(res.output, FinalAnswer)
    assert res.output.answer == "37%"
    assert res.steps[1].thinking == "Checking rain %"
    assert res.total_usage.total_tokens == 100


def test_stage2_track_a_has_zero_pydantic_ai_imports() -> None:
    stage2_dir = REPO_ROOT / "src" / "harness_lab" / "stages" / "s02_manual_vs_iter"
    for filename in ("__init__.py", "tools.py", "track_a_loop.py"):
        source = (stage2_dir / filename).read_text(encoding="utf-8")
        tree = ast.parse(source)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not alias.name.startswith("pydantic_ai"), (
                        f"{filename} imports {alias.name}"
                    )
            elif isinstance(node, ast.ImportFrom) and node.module is not None:
                assert not node.module.startswith("pydantic_ai"), (
                    f"{filename} imports from {node.module}"
                )
