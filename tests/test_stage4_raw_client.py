"""Offline deterministic tests for Stage 4 Part 4.2 (`raw_mcp_client.py`)."""

from __future__ import annotations

import ast
import asyncio
from pathlib import Path

import pytest

from harness_lab.mcp_servers.raw_mcp_client import (
    RawMcpClient,
    extract_resource_json,
    extract_tool_json,
    lab_kv_server_params,
    mcp_tools_to_openai_schema,
    read_mcp_trace_frames,
)


def test_raw_mcp_client_full_stdio_roundtrip_and_wire_frames(tmp_path: Path) -> None:
    trace_path = tmp_path / "s4-raw-mcp.jsonl"
    params = lab_kv_server_params(db_name="raw_roundtrip.db", sandbox_root=tmp_path)

    async def exercise() -> tuple:
        async with RawMcpClient(params, run_id="s4-test", trace_path=trace_path) as client:
            assert client.initialize_result is not None
            init_info = {
                "server_name": client.initialize_result.server_info.name,
                "has_tools": client.initialize_result.capabilities.tools is not None,
                "has_resources": client.initialize_result.capabilities.resources is not None,
                "has_prompts": client.initialize_result.capabilities.prompts is not None,
            }

            tools = [t.name for t in await client.list_tools()]
            set_out = extract_tool_json(
                await client.call_tool(
                    "kv_set",
                    {
                        "key": "place:bcn:cal-pep",
                        "value": "Counter tapas in El Born",
                        "tags": ["barcelona", "food"],
                    },
                )
            )
            get_out = extract_tool_json(
                await client.call_tool("kv_get", {"key": "place:bcn:cal-pep"})
            )
            search_out = extract_tool_json(
                await client.call_tool("kv_search", {"query": "Born", "tag": "barcelona"})
            )
            stats_out = extract_tool_json(await client.call_tool("kv_stats"))

            resources = [str(r.uri) for r in await client.list_resources()]
            schema_out = extract_resource_json(await client.read_resource("kv://schema"))
            recent_out = extract_resource_json(await client.read_resource("kv://recent-entries"))

            prompts = await client.list_prompts()
            assert [p.name for p in prompts] == ["audit_entries"]
            prompt_res = await client.get_prompt("audit_entries", {"topic": "barcelona"})
            prompt_text = prompt_res.messages[0].content.text

            del_out = extract_tool_json(
                await client.call_tool("kv_delete", {"key": "place:bcn:cal-pep"})
            )
            return (
                init_info,
                tools,
                set_out,
                get_out,
                search_out,
                stats_out,
                resources,
                schema_out,
                recent_out,
                prompt_text,
                del_out,
                client.frames,
            )

    (
        init_info,
        tools,
        set_out,
        get_out,
        search_out,
        stats_out,
        resources,
        schema_out,
        recent_out,
        prompt_text,
        del_out,
        frames,
    ) = asyncio.run(exercise())

    assert init_info == {
        "server_name": "harness-lab-kv",
        "has_tools": True,
        "has_resources": True,
        "has_prompts": True,
    }
    assert set(tools) == {"kv_set", "kv_get", "kv_delete", "kv_search", "kv_stats"}
    assert set_out["action"] == "created"
    assert get_out["entry"]["value"] == "Counter tapas in El Born"
    assert search_out["count"] == 1
    assert stats_out["total_entries"] == 1
    assert set(resources) == {"kv://schema", "kv://recent-entries"}
    assert schema_out["table"] == "kv_entries"
    assert recent_out["entries"][0]["key"] == "place:bcn:cal-pep"
    assert "barcelona" in prompt_text
    assert del_out == {"deleted": True, "key": "place:bcn:cal-pep"}

    # Verify JSON-RPC 2.0 framing, ordering, and request/response correlation
    assert [f.seq for f in frames] == list(range(1, len(frames) + 1))
    assert all(f.payload.get("jsonrpc") == "2.0" for f in frames)

    client_methods = [f.method for f in frames if f.direction == "client->server"]
    assert client_methods[:3] == ["initialize", "notifications/initialized", "tools/list"]
    for expected in (
        "tools/call",
        "resources/list",
        "resources/read",
        "prompts/list",
        "prompts/get",
    ):
        assert expected in client_methods

    request_ids = {f.rpc_id for f in frames if f.kind == "request"}
    response_ids = {f.rpc_id for f in frames if f.kind == "response"}
    assert request_ids == response_ids

    disk_frames = read_mcp_trace_frames(trace_path)
    assert disk_frames == frames


def test_mcp_tools_to_openai_schema_translation(tmp_path: Path) -> None:
    params = lab_kv_server_params(db_name="schema_map.db", sandbox_root=tmp_path)

    async def fetch_tools() -> list:
        async with RawMcpClient(params) as client:
            return await client.list_tools()

    tools = asyncio.run(fetch_tools())
    openai_tools = mcp_tools_to_openai_schema(tools, prefix="kv_")

    by_name = {item["function"]["name"]: item for item in openai_tools}
    assert set(by_name.keys()) == {
        "kv_kv_set",
        "kv_kv_get",
        "kv_kv_delete",
        "kv_kv_search",
        "kv_kv_stats",
    }
    for item in openai_tools:
        assert item["type"] == "function"
        assert item["function"]["description"]
        assert item["function"]["parameters"]["type"] == "object"

    kv_set_params = by_name["kv_kv_set"]["function"]["parameters"]
    assert set(kv_set_params["required"]) >= {"key", "value"}


def test_raw_mcp_client_track_a_isolation_and_error_handling(tmp_path: Path) -> None:
    client_path = (
        Path(__file__).resolve().parents[1]
        / "src"
        / "harness_lab"
        / "mcp_servers"
        / "raw_mcp_client.py"
    )
    tree = ast.parse(client_path.read_text(encoding="utf-8"))
    imported_modules: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported_modules.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported_modules.append(node.module)
    assert not any(mod.startswith("pydantic_ai") for mod in imported_modules)

    params = lab_kv_server_params(db_name="err.db", sandbox_root=tmp_path)
    unentered = RawMcpClient(params)
    with pytest.raises(RuntimeError, match="async with"):
        asyncio.run(unentered.list_tools())

    async def call_unknown_tool() -> tuple[bool, list]:
        async with RawMcpClient(params) as client:
            result = await client.call_tool("nonexistent_tool", {})
            return result.is_error, client.frames

    is_error, frames = asyncio.run(call_unknown_tool())
    assert is_error is True
    assert any(f.direction == "server->client" for f in frames)
