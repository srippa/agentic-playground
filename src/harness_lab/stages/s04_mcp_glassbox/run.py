"""Stage 4 Part 4.3 — Cross-track MCP Glass-Box runner & Rich `--xray` renderer."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from rich.console import Console
from rich.markup import escape
from rich.panel import Panel
from rich.table import Table

from harness_lab.config import LabConfig
from harness_lab.core.sandbox import get_sandbox_root
from harness_lab.mcp_servers.raw_mcp_client import (
    McpWireFrame,
    RawMcpClient,
    lab_kv_server_params,
    mcp_tools_to_openai_schema,
)
from harness_lab.stages.s04_mcp_glassbox.track_b_mcp import (
    STAGE4_SCENARIOS,
    Stage4Scenario,
    TrackBMcpRunResult,
    run_track_b_mcp,
)

Stage4Mode = Literal["both", "manual", "pydantic"]


@dataclass(frozen=True, slots=True)
class Stage4Report:
    """Combined Track A (raw JSON-RPC `stdio`) + Track B (`MCPToolset`) Stage 4 report."""

    run_id: str
    scenario: Stage4Scenario
    mode: Stage4Mode
    offline: bool
    sandbox_root: Path
    db_name: str
    mcp_trace_path: Path | None
    track_a_frames: list[McpWireFrame]
    track_a_openai_tools: list[dict[str, Any]]
    track_a_elapsed_ms: float | None
    track_b_result: TrackBMcpRunResult | None


async def _run_track_a_probe(
    *,
    run_id: str,
    db_name: str,
    sandbox_root: Path,
    trace_path: Path | None,
) -> tuple[list[McpWireFrame], list[dict[str, Any]], float]:
    started = time.perf_counter()
    params = lab_kv_server_params(db_name=db_name, sandbox_root=sandbox_root)
    async with RawMcpClient(params, run_id=run_id, trace_path=trace_path) as client:
        tools = await client.list_tools()
        openai_tools = mcp_tools_to_openai_schema(tools, prefix="mcp_")
        await client.call_tool(
            "kv_set",
            {
                "key": "place:bcn:el-xampanyet",
                "value": "Lively cava bar in El Born (open Tue-Sun evenings).",
                "tags": ["barcelona", "tapas"],
            },
        )
        await client.call_tool("kv_get", {"key": "place:bcn:el-xampanyet"})
        await client.read_resource("kv://schema")
        await client.get_prompt("audit_entries", {"topic": "barcelona"})
        await client.call_tool("kv_delete", {"key": "place:bcn:el-xampanyet"})
        frames = client.frames
    elapsed_ms = (time.perf_counter() - started) * 1000.0
    return frames, openai_tools, elapsed_ms


async def run_stage4(
    config: LabConfig,
    *,
    profile_name: str | None = None,
    mode: Stage4Mode = "both",
    scenario: Stage4Scenario = "roundtrip",
    offline: bool = True,
    hitl_mode: Literal["prompt", "approve", "deny"] = "approve",
    sandbox_root: Path | None = None,
    traces_dir: Path | None = Path("traces"),
) -> Stage4Report:
    """Execute Stage 4 Track A raw JSON-RPC `stdio` probe and/or Track B `MCPToolset`."""
    if scenario not in STAGE4_SCENARIOS:
        raise ValueError(f"Unknown Stage 4 scenario '{scenario}'. Valid: {STAGE4_SCENARIOS}.")
    if mode not in ("both", "manual", "pydantic"):
        raise ValueError(f"Invalid mode '{mode}'. Expected 'both', 'manual', or 'pydantic'.")

    active_sandbox = (
        Path(sandbox_root).resolve() if sandbox_root is not None else get_sandbox_root()
    )
    active_sandbox.mkdir(parents=True, exist_ok=True)
    run_id = f"s04-{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}"

    trace_path = (
        Path(traces_dir) / f"{run_id}-mcp.jsonl"
        if traces_dir is not None and mode in ("both", "manual")
        else None
    )

    track_a_frames: list[McpWireFrame] = []
    track_a_openai_tools: list[dict[str, Any]] = []
    track_a_elapsed_ms: float | None = None
    if mode in ("both", "manual"):
        track_a_frames, track_a_openai_tools, track_a_elapsed_ms = await _run_track_a_probe(
            run_id=run_id,
            db_name="stage4_track_a.db",
            sandbox_root=active_sandbox,
            trace_path=trace_path,
        )

    track_b_result: TrackBMcpRunResult | None = None
    if mode in ("both", "pydantic"):
        profile = None if offline else config.get_profile(profile_name)
        resolved_hitl: Literal["approve", "deny"] = (
            "deny" if hitl_mode == "deny" else "approve"
        )
        track_b_result = await run_track_b_mcp(
            scenario=scenario,
            offline=offline,
            hitl_mode=resolved_hitl,
            db_name="stage4_track_b.db",
            sandbox_root=active_sandbox,
            profile=profile,
            traces_dir=traces_dir,
            run_id=run_id,
        )

    return Stage4Report(
        run_id=run_id,
        scenario=scenario,
        mode=mode,
        offline=offline,
        sandbox_root=active_sandbox,
        db_name="stage4_track_b.db",
        mcp_trace_path=trace_path,
        track_a_frames=track_a_frames,
        track_a_openai_tools=track_a_openai_tools,
        track_a_elapsed_ms=track_a_elapsed_ms,
        track_b_result=track_b_result,
    )


def _preview_payload(payload: dict[str, Any], limit: int = 84) -> str:
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    if len(raw) <= limit:
        return raw
    return raw[: limit - 3] + "..."


def render_stage4_report(
    report: Stage4Report,
    console: Console,
    *,
    xray: bool = False,
) -> None:
    """Render Stage 4 cross-track comparison and optional `--xray` JSON-RPC 2.0 frames."""
    header = (
        f"Run ID: [bold]{escape(report.run_id)}[/bold] | "
        f"Scenario: [bold cyan]{escape(report.scenario)}[/bold cyan] | "
        f"Mode: [bold]{escape(report.mode)}[/bold] | "
        f"Offline: [bold]{report.offline}[/bold]\n"
        f"Sandbox: {escape(str(report.sandbox_root))}"
    )
    if report.mcp_trace_path is not None:
        header += f"\nMCP JSONL Trace: {escape(str(report.mcp_trace_path))}"
    console.print(Panel(header, title="Stage 4 — MCP Glass Box", expand=False))

    if report.mode in ("both", "manual"):
        methods = [f.method for f in report.track_a_frames if f.method]
        a_summary = (
            f"Captured JSON-RPC 2.0 frames: [bold]{len(report.track_a_frames)}[/bold] "
            f"({report.track_a_elapsed_ms or 0.0:.1f} ms)\n"
            f"Wire methods: {', '.join(methods)}\n"
            f"Translated OpenAI `tools`: [bold]{len(report.track_a_openai_tools)}[/bold] "
            "(LLM sees standard function schemas, unaware of MCP)"
        )
        console.print(Panel(a_summary, title="Track A — Raw JSON-RPC 2.0 stdio", expand=False))

        if xray and report.track_a_frames:
            frame_table = Table(title="MCP JSON-RPC 2.0 Wire Frames (--xray)")
            frame_table.add_column("Seq", justify="right")
            frame_table.add_column("Direction")
            frame_table.add_column("Kind")
            frame_table.add_column("RPC ID", justify="right")
            frame_table.add_column("Method")
            frame_table.add_column("Payload Preview")
            for frame in report.track_a_frames:
                frame_table.add_row(
                    str(frame.seq),
                    frame.direction,
                    frame.kind,
                    "-" if frame.rpc_id is None else str(frame.rpc_id),
                    frame.method or "-",
                    escape(_preview_payload(frame.payload)),
                )
            console.print(frame_table)

            if report.track_a_openai_tools:
                sample_json = json.dumps(report.track_a_openai_tools[0], indent=2)
                console.print(
                    Panel(
                        escape(sample_json),
                        title="Track A OpenAI Tool Schema Translation (Sample 1)",
                        expand=False,
                    )
                )

    if report.track_b_result is not None:
        res = report.track_b_result
        b_lines = [
            f"Transport: [bold]{escape(res.transport)}[/bold] ({res.elapsed_ms:.1f} ms)",
            f"Native sandbox tools ({len(res.native_tool_names)}): "
            f"{', '.join(res.native_tool_names)}",
            f"Prefixed MCP tools ({len(res.prefixed_tool_names)}): "
            f"{', '.join(res.prefixed_tool_names)}",
            f"Hot Push Resources: kv://schema ({res.hot_push_schema_chars} chars), "
            f"kv://recent-entries ({res.hot_push_recent_chars} chars)",
            f"Prompt (`audit_entries`): {escape(res.prompt_preview[:100])}",
        ]
        if res.deferred_tool_calls:
            calls_desc = ", ".join(
                f"{name} -> approved={res.hitl_decisions.get(cid, False)}"
                for (name, _), cid in zip(
                    res.deferred_tool_calls,
                    res.hitl_decisions.keys(),
                    strict=False,
                )
            )
            b_lines.append(f"HITL Deferred Calls: {escape(calls_desc)}")
        b_lines.append(f"Final Output: [green]{escape(res.final_output)}[/green]")
        console.print(
            Panel(
                "\n".join(b_lines),
                title="Track B — PydanticAI MCPToolset + Stage 3 Guardrails",
                expand=False,
            )
        )

        if xray and res.audit_events:
            audit_table = Table(title="Stage 3 GuardrailToolset Audit Log (Track B)")
            audit_table.add_column("Tool")
            audit_table.add_column("Status")
            audit_table.add_column("Framed")
            audit_table.add_column("Truncated")
            audit_table.add_column("Duration", justify="right")
            for ev in res.audit_events:
                audit_table.add_row(
                    escape(ev.tool_name),
                    ev.status,
                    str(ev.framed),
                    str(ev.truncated),
                    f"{ev.duration_ms:.1f} ms",
                )
            console.print(audit_table)
