"""Offline deterministic tests for Stage 4 Part 4.3 (`MCPToolset` + `lab stage 4`)."""

from __future__ import annotations

import asyncio
import subprocess
import sys
from pathlib import Path

from rich.console import Console

from harness_lab.cli import main
from harness_lab.mcp_servers.raw_mcp_client import read_mcp_trace_frames
from harness_lab.stages.s04_mcp_glassbox.track_b_mcp import run_track_b_mcp


def test_track_b_mcp_roundtrip_merges_native_and_prefixed_mcp_tools(tmp_path: Path) -> None:
    res = asyncio.run(
        run_track_b_mcp(
            scenario="roundtrip",
            offline=True,
            db_name="tb_roundtrip.db",
            sandbox_root=tmp_path,
        )
    )
    assert res.transport == "stdio"
    assert set(res.prefixed_tool_names) == {
        "mcp_kv_set",
        "mcp_kv_get",
        "mcp_kv_delete",
        "mcp_kv_search",
        "mcp_kv_stats",
    }
    assert "eval_math" in res.native_tool_names
    assert res.hot_push_schema_chars > 50
    assert res.hot_push_recent_chars > 10
    assert "barcelona" in res.prompt_preview
    assert "eval_math=42" in res.final_output
    assert "mcp_kv_search framed=True" in res.final_output

    by_tool = {ev.tool_name: ev for ev in res.audit_events}
    assert by_tool["eval_math"].status == "ok"
    assert by_tool["mcp_kv_search"].status == "ok"
    assert by_tool["mcp_kv_search"].framed is True


def test_track_b_mcp_filtered_subset_hides_mutating_tools(tmp_path: Path) -> None:
    res = asyncio.run(
        run_track_b_mcp(
            scenario="filtered",
            offline=True,
            db_name="tb_filtered.db",
            sandbox_root=tmp_path,
        )
    )
    assert res.prefixed_tool_names == ["mcp_kv_get", "mcp_kv_search", "mcp_kv_stats"]
    assert "writes_hidden=True" in res.final_output
    assert any(ev.tool_name == "mcp_kv_stats" and ev.framed for ev in res.audit_events)


def test_track_b_mcp_hitl_approve_and_deny_on_mcp_writes(tmp_path: Path) -> None:
    approved_res = asyncio.run(
        run_track_b_mcp(
            scenario="hitl",
            offline=True,
            hitl_mode="approve",
            db_name="tb_hitl_ok.db",
            sandbox_root=tmp_path,
        )
    )
    assert len(approved_res.deferred_tool_calls) == 1
    assert approved_res.deferred_tool_calls[0][0] == "mcp_kv_set"
    assert all(approved_res.hitl_decisions.values())
    assert "approved and stored" in approved_res.final_output
    assert any(
        ev.tool_name == "mcp_kv_set" and ev.status == "ok"
        for ev in approved_res.audit_events
    )

    denied_res = asyncio.run(
        run_track_b_mcp(
            scenario="hitl",
            offline=True,
            hitl_mode="deny",
            db_name="tb_hitl_deny.db",
            sandbox_root=tmp_path,
        )
    )
    assert len(denied_res.deferred_tool_calls) == 1
    assert denied_res.deferred_tool_calls[0][0] == "mcp_kv_set"
    assert not any(denied_res.hitl_decisions.values())
    assert "denied by HITL guardrail" in denied_res.final_output
    assert not any(ev.tool_name == "mcp_kv_set" for ev in denied_res.audit_events)


def test_track_b_streamable_http_loopback_probe(tmp_path: Path) -> None:
    res = asyncio.run(
        run_track_b_mcp(
            scenario="http-probe",
            offline=True,
            db_name="tb_http.db",
            sandbox_root=tmp_path,
        )
    )
    assert res.transport == "streamable-http"
    assert "eval_math=42" in res.final_output
    assert "mcp_kv_search framed=True" in res.final_output
    assert any(ev.tool_name == "mcp_kv_search" and ev.framed for ev in res.audit_events)


def test_cli_lab_stage_4_offline_xray_and_clean_stderr(tmp_path: Path) -> None:
    traces_dir = tmp_path / "traces"
    rec = Console(record=True, width=140)
    exit_code = main(
        [
            "stage",
            "4",
            "--offline",
            "--xray",
            "--sandbox-dir",
            str(tmp_path),
            "--traces-dir",
            str(traces_dir),
        ],
        console=rec,
    )
    assert exit_code == 0
    output = rec.export_text()
    assert "Stage 4 — MCP Glass Box" in output
    assert "Track A — Raw JSON-RPC 2.0 stdio" in output
    assert "Track B — PydanticAI MCPToolset + Stage 3 Guardrails" in output
    assert "tools/list" in output
    assert "mcp_kv_search" in output

    trace_files = list(traces_dir.glob("s04-*-mcp.jsonl"))
    assert len(trace_files) == 1
    frames = read_mcp_trace_frames(trace_files[0])
    assert any(f.method == "initialize" for f in frames)
    assert any(f.method == "tools/call" for f in frames)

    # Confirm PEP 562 lazy package init removed the `runpy` RuntimeWarning on stderr
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "harness_lab.mcp_servers.lab_kv_server",
            "--sandbox-dir",
            str(tmp_path),
            "--db-name",
            "clean_stderr.db",
        ],
        input=b"",
        capture_output=True,
        shell=False,
        timeout=10,
        check=False,
    )
    assert proc.returncode == 0
    assert proc.stdout == b""
    assert b"RuntimeWarning" not in proc.stderr
