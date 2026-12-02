"""Offline deterministic unit tests for Stage 4 Part 4.1 (`lab_kv_server.py`)."""

from __future__ import annotations

import ast
import asyncio
import json
import subprocess
import sys
from pathlib import Path

import pytest

from harness_lab.core.sandbox import SandboxViolationError
from harness_lab.mcp_servers.lab_kv_server import (
    KVStore,
    create_lab_kv_server,
    validate_loopback_host,
)


def test_kv_store_sandbox_containment_blocks_escapes(tmp_path: Path) -> None:
    outside = tmp_path.parent / "outside_kv.db"
    symlink_escape = tmp_path / "escape_link.db"
    symlink_escape.symlink_to(outside)

    for bad_name in (
        "../escape.db",
        "/tmp/escape.db",
        "subdir/nested.db",
        "notes.txt",
        ".env",
        "escape_link.db",
    ):
        with pytest.raises(SandboxViolationError):
            KVStore(db_name=bad_name, sandbox_root=tmp_path)


def test_kv_store_crud_search_and_stats(tmp_path: Path) -> None:
    store = KVStore(db_name="unit_kv.db", sandbox_root=tmp_path)

    with pytest.raises(ValueError, match="non-empty"):
        store.set("   ", "ignored")

    created = store.set(
        "bcn:cal-pep",
        "Tapas bar near Born",
        tags=["barcelona", "food", "barcelona"],
    )
    assert created["status"] == "ok"
    assert created["action"] == "created"
    assert created["entry"]["tags"] == ["barcelona", "food"]

    updated = store.set("bcn:cal-pep", "Counter tapas bar in El Born", tags=["food", "bcn"])
    assert updated["action"] == "updated"

    store.set("bcn:picasso", "Book timed museum ticket early", tags=["museum", "bcn"])

    hit = store.get("bcn:cal-pep")
    assert hit["found"] is True
    assert hit["entry"]["value"] == "Counter tapas bar in El Born"

    miss = store.get("missing-key")
    assert miss == {"found": False, "key": "missing-key"}

    by_query = store.search(query="tapas")
    assert by_query["count"] == 1
    assert by_query["entries"][0]["key"] == "bcn:cal-pep"

    by_tag = store.search(tag="bcn", limit=1)
    assert by_tag["count"] == 1

    stats = store.stats()
    assert stats["db_name"] == "unit_kv.db"
    assert stats["total_entries"] == 2
    assert stats["tag_counts"] == {"bcn": 2, "food": 1, "museum": 1}
    assert stats["latest_updated_at"] is not None

    deleted = store.delete("bcn:picasso")
    assert deleted == {"deleted": True, "key": "bcn:picasso"}
    assert store.delete("bcn:picasso") == {"deleted": False, "key": "bcn:picasso"}


def test_mcp_server_registers_all_three_primitives(tmp_path: Path) -> None:
    server = create_lab_kv_server(db_name="primitives.db", sandbox_root=tmp_path)

    async def inspect() -> tuple[dict[str, object], list[str], list[str]]:
        tools = {tool.name: tool for tool in await server.list_tools()}
        resources = [str(res.uri) for res in await server.list_resources()]
        prompts = [prompt.name for prompt in await server.list_prompts()]
        return tools, resources, prompts

    tools, resources, prompts = asyncio.run(inspect())
    assert set(tools.keys()) == {"kv_set", "kv_get", "kv_delete", "kv_search", "kv_stats"}
    assert tools["kv_get"].annotations is not None
    assert tools["kv_get"].annotations.read_only_hint is True
    assert tools["kv_delete"].annotations is not None
    assert tools["kv_delete"].annotations.destructive_hint is True
    assert set(resources) == {"kv://schema", "kv://recent-entries"}
    assert prompts == ["audit_entries"]


def test_mcp_server_executes_tools_resources_and_prompts(tmp_path: Path) -> None:
    server = create_lab_kv_server(db_name="exec.db", sandbox_root=tmp_path)

    async def exercise() -> tuple[dict, dict, dict, dict, dict, dict, dict, str]:
        set_res = await server.call_tool(
            "kv_set",
            {"key": "trip:hotel", "value": "Eixample quiet street", "tags": ["barcelona", "stay"]},
        )
        get_res = await server.call_tool("kv_get", {"key": "trip:hotel"})
        search_res = await server.call_tool("kv_search", {"query": "Eixample"})
        stats_res = await server.call_tool("kv_stats", {})

        schema_blocks = list(await server.read_resource("kv://schema"))
        recent_blocks = list(await server.read_resource("kv://recent-entries"))
        prompt_res = await server.get_prompt("audit_entries", {"topic": "barcelona"})
        del_res = await server.call_tool("kv_delete", {"key": "trip:hotel"})

        return (
            json.loads(set_res.content[0].text),
            json.loads(get_res.content[0].text),
            json.loads(search_res.content[0].text),
            json.loads(stats_res.content[0].text),
            json.loads(del_res.content[0].text),
            json.loads(schema_blocks[0].content),
            json.loads(recent_blocks[0].content),
            prompt_res.messages[0].content.text,
        )

    set_out, get_out, search_out, stats_out, del_out, schema_out, recent_out, prompt_text = (
        asyncio.run(exercise())
    )
    assert set_out["action"] == "created"
    assert get_out["entry"]["value"] == "Eixample quiet street"
    assert search_out["count"] == 1
    assert stats_out["total_entries"] == 1
    assert del_out == {"deleted": True, "key": "trip:hotel"}
    assert schema_out["table"] == "kv_entries"
    assert recent_out["entries"][0]["key"] == "trip:hotel"
    assert "barcelona" in prompt_text
    assert "untrusted data" in prompt_text


def test_lab_kv_server_isolation_loopback_and_stdio_hygiene(tmp_path: Path) -> None:
    server_path = (
        Path(__file__).resolve().parents[1]
        / "src"
        / "harness_lab"
        / "mcp_servers"
        / "lab_kv_server.py"
    )
    tree = ast.parse(server_path.read_text(encoding="utf-8"))
    imported_modules: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported_modules.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported_modules.append(node.module)
    assert not any(mod.startswith("pydantic_ai") for mod in imported_modules)

    assert validate_loopback_host("127.0.0.1") == "127.0.0.1"
    assert validate_loopback_host("localhost") == "localhost"
    with pytest.raises(ValueError, match="loopback"):
        validate_loopback_host("0.0.0.0")

    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "harness_lab.mcp_servers.lab_kv_server",
            "--sandbox-dir",
            str(tmp_path),
            "--db-name",
            "stdio_test.db",
        ],
        input=b"",
        capture_output=True,
        shell=False,
        timeout=10,
        check=False,
    )
    assert proc.returncode == 0
    assert proc.stdout == b""
